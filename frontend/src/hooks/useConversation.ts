// 对话交互 Hook（task 8.10）：组合 useWebSocket 与 conversationStore，
// 暴露 submit / interrupt / approve；WS 不可用时 REST 兜底提交。
// 注意：每个会话只能调用一次（连接由 useWebSocket 建立），
// 在 SessionWorkspace 层调用后向下传 props。

import { useCallback, useMemo } from 'react';
import { submitTurnRest } from '../api/sessions';
import { errorStatus, extractErrorDetail } from '../api/client';
import { useConversationStore } from '../store/conversationStore';
import { isTaskRunning, useTaskStore } from '../store/taskStore';
import { useUiStore } from '../store/uiStore';
import { useSessionStore } from '../store/sessionStore';
import { useWsStore } from '../store/wsStore';
import type { Message } from '../types/conversation';
import { isModelSwitchCommand } from '../utils/model';
import { sanitizeUserInput } from '../utils/sanitize';
import { useWebSocket } from '../ws/useWebSocket';
import type { UseWebSocketResult } from '../ws/useWebSocket';

// 稳定的空值引用（避免 selector 每次返回新对象导致重渲染循环）
const EMPTY_MESSAGES: Message[] = [];
const EMPTY_HISTORY: string[] = [];

export interface UseConversationResult {
  messages: Message[];
  turnActive: boolean;
  todoMarkdown: string;
  inputHistory: string[];
  ws: UseWebSocketResult;
  /** 清理后提交；WS 断开时回退 REST（阻塞式）。返回是否已受理。 */
  submit: (rawText: string) => boolean;
  interrupt: () => boolean;
  approve: UseWebSocketResult['approve'];
  clearMessages: () => void;
}

export function useConversation(sessionId: string | null): UseConversationResult {
  const ws = useWebSocket(sessionId);

  const messages = useConversationStore((s) =>
    sessionId ? (s.conversations[sessionId]?.messages ?? EMPTY_MESSAGES) : EMPTY_MESSAGES,
  );
  const turnActive = useConversationStore((s) =>
    sessionId ? (s.conversations[sessionId]?.turnActive ?? false) : false,
  );
  const todoMarkdown = useConversationStore((s) =>
    sessionId ? (s.conversations[sessionId]?.todoMarkdown ?? '') : '',
  );
  const inputHistory = useConversationStore((s) =>
    sessionId ? (s.conversations[sessionId]?.inputHistory ?? EMPTY_HISTORY) : EMPTY_HISTORY,
  );

  const submit = useCallback(
    (rawText: string): boolean => {
      if (!sessionId) return false;
      const text = sanitizeUserInput(rawText);
      if (!text) return false;
      // 新一轮开始：清除上一轮的失败标记（「编辑重试」条随之消失）
      useConversationStore.getState().clearLastTurnFailed(sessionId);
      // 静默切换执行策略：随本轮提交携带当前偏好，由后端比对差异后
      // 内部下发 /permissions set（不暴露命令文本到对话栏）。
      const permissionMode = useUiStore.getState().executionPolicy;
      // 乐观同步会话策略：审批卡片是否显示按 session.permission_policy 判断，
      // 后端切换成功后该值需与服务端一致（否则 default 下审批被误忽略）。
      const session = useSessionStore.getState().sessions[sessionId];
      if (session && session.permission_policy !== permissionMode) {
        useSessionStore.getState().patchSession(sessionId, {
          permission_policy: permissionMode,
        });
      }
      const isModelCmd = isModelSwitchCommand(text);
      // 已上传需求文档（read-document 解析后注入 agent）；/model 切换命令不携带附件、
      // 也不标记为已消费，避免切模型时把附件拼进命令触发 AI 读文件或误清空附件栏。
      const files = isModelCmd
        ? []
        : (useConversationStore
            .getState()
            .conversations[sessionId]?.uploadedDocs.map((d) => d.path) ?? []);
      // 记录本轮已消费的文档：轮次结束后据此从输入框移除附件
      // （轮次执行中上传的文档不在本轮 files 内，保留到下一轮）
      if (!isModelCmd) {
        useConversationStore.getState().markTurnFiles(sessionId, files);
      }
      if (ws.submit(text, permissionMode, isModelCmd ? undefined : files)) {
        if (!isModelCmd) useTaskStore.getState().startTask(sessionId);
        return true;
      }

      // REST 兜底：WS 未就绪时阻塞式提交（design：REST 是兜底通道）
      const conv = useConversationStore.getState();
      let taskId: string | null = null;
      if (!isModelSwitchCommand(text)) {
        conv.addUserMessage(sessionId, text);
        taskId = useTaskStore.getState().startTask(sessionId);
      }
      conv.pushInputHistory(sessionId, text);
      void submitTurnRest(sessionId, text, permissionMode, files)
        .then((turn) => {
          if (taskId && !isTaskRunning(taskId)) return;
          const store = useConversationStore.getState();
          // 双通道去重：WS 兜底期间恢复并流式推送了同一轮次时，
          // REST 的权威全文以 replace 语义落盘，避免 append 重复拼接。
          const alreadyStreamed = store.conversations[sessionId]?.messages.some(
            (m) => m.kind === 'assistant' && m.turnIndex === turn.turn_index,
          );
          if (turn.assistant_text) {
            if (alreadyStreamed) {
              store.replaceAssistantText(sessionId, turn.turn_index, turn.assistant_text);
            } else {
              store.appendAssistantText(sessionId, turn.turn_index, turn.assistant_text);
            }
          }
          useTaskStore.getState().finishTask(sessionId, {
            taskId: taskId ?? undefined,
            turnIndex: turn.turn_index,
            status:
              turn.status === 'failed' || turn.status === 'timed_out'
                ? 'failed'
                : turn.status === 'interrupted'
                  ? 'interrupted'
                  : 'completed',
            hasArtifact: turn.has_artifact ?? false,
            error: turn.error_message ?? undefined,
          });
          store.completeTurn(sessionId, turn.turn_index, {
            interrupted: turn.status === 'interrupted',
            hasArtifact: turn.has_artifact ?? false,
            filename: turn.filename ?? null,
          });
          // 同步补发基准，避免后续 WS 重连重复补发该轮次
          useWsStore.getState().setLastTurnIndex(sessionId, turn.turn_index);
          // 本轮结束：移除已消费的需求文档（与 WS turn_complete 路径一致）
          store.clearConsumedDocs(sessionId);
          const turnMessages = (
            store.conversations[sessionId]?.messages ?? []
          ).filter((m) => m.turnIndex === turn.turn_index);
          const usedBuildToolsThisTurn = turnMessages.some((m) => {
            if (m.kind !== 'tool') return false;
            const name = m.toolCall.toolName;
            if (name === 'skill') {
              const skillName = String(m.toolCall.input?.name ?? m.toolCall.input?.skill ?? '');
              return skillName !== 'read-document';
            }
            return (
              name === 'write' ||
              name === 'write_file' ||
              name === 'edit' ||
              name === 'edit_file' ||
              name === 'bash' ||
              name === 'agent'
            );
          });
          const askedQuestionThisTurn = turnMessages.some((m) => m.kind === 'question');
          if (turn.error_message) {
            store.addSystemMessage(sessionId, 'error', turn.error_message);
          } else if (
            turn.status === 'completed' &&
            !(turn.has_artifact ?? false) &&
            usedBuildToolsThisTurn &&
            !askedQuestionThisTurn
          ) {
            store.addSystemMessage(
              sessionId,
              'warning',
              '本轮未生成页面产物，如需继续生成请输入「继续」',
            );
          }
        })
        .catch(async (err: unknown) => {
          if (taskId && !isTaskRunning(taskId)) return;
          const store = useConversationStore.getState();
          const status = errorStatus(err);
          const detail = (await extractErrorDetail(err)) ?? '提交失败';
          if (taskId) {
            if (status === 502) {
              useTaskStore.getState().finishTask(sessionId, {
                taskId,
                status: 'failed',
                error: detail,
              });
            } else {
              useTaskStore.getState().rejectTask(sessionId, taskId);
            }
          }
          store.setTurnActive(sessionId, false);
          // 提交未受理：本轮没有真正消费文档，撤销「已消费」标记（附件保留）
          store.clearPendingTurnFiles(sessionId);
          // 409：会话未在本节点 live（cold/让位中），REST 兜底不可用
          if (status === 409) {
            store.addSystemMessage(sessionId, 'error', '会话未激活，请等待 WS 连接就绪后重试');
            return;
          }
          store.addSystemMessage(sessionId, 'error', detail);
        });
      return true;
    },
    [sessionId, ws],
  );

  const clearMessages = useCallback(() => {
    if (sessionId) useConversationStore.getState().clearMessages(sessionId);
  }, [sessionId]);

  // useMemo 化：引用稳定，避免调用方 effect 依赖 conversation 每帧重入
  // （zustand 同步订阅通知打断 React 批处理时会导致 setState 无限循环）。
  return useMemo(
    () => ({
      messages,
      turnActive,
      todoMarkdown,
      inputHistory,
      ws,
      submit,
      interrupt: ws.interrupt,
      approve: ws.approve,
      clearMessages,
    }),
    [
      messages,
      turnActive,
      todoMarkdown,
      inputHistory,
      ws,
      submit,
      clearMessages,
    ],
  );
}
