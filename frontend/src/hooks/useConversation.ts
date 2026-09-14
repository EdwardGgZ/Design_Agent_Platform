// 对话交互 Hook（task 8.10）：组合 useWebSocket 与 conversationStore，
// 暴露 submit / interrupt / approve；WS 不可用时 REST 兜底提交。
// 注意：每个会话只能调用一次（连接由 useWebSocket 建立），
// 在 SessionWorkspace 层调用后向下传 props。

import { useCallback, useMemo } from 'react';
import { submitTurnRest } from '../api/sessions';
import { errorStatus, extractErrorDetail } from '../api/client';
import { useConversationStore } from '../store/conversationStore';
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
      // 已上传需求文档（read-document 解析后注入 agent）
      const files = useConversationStore
        .getState()
        .conversations[sessionId]?.uploadedDocs.map((d) => d.path) ?? [];
      // 记录本轮已消费的文档：轮次结束后据此从输入框移除附件
      // （轮次执行中上传的文档不在本轮 files 内，保留到下一轮）
      useConversationStore.getState().markTurnFiles(sessionId, files);
      if (ws.submit(text, permissionMode, files)) return true;

      // REST 兜底：WS 未就绪时阻塞式提交（design：REST 是兜底通道）
      const conv = useConversationStore.getState();
      if (!isModelSwitchCommand(text)) {
        conv.addUserMessage(sessionId, text);
      }
      conv.pushInputHistory(sessionId, text);
      void submitTurnRest(sessionId, text, permissionMode, files)
        .then((turn) => {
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
          store.completeTurn(sessionId, turn.turn_index, {
            interrupted: turn.status === 'interrupted',
            hasArtifact: turn.has_artifact ?? false,
            filename: turn.filename ?? null,
          });
          // 同步补发基准，避免后续 WS 重连重复补发该轮次（A6）
          useWsStore.getState().setLastTurnIndex(sessionId, turn.turn_index);
          // 本轮结束：移除已消费的需求文档（与 WS turn_complete 路径一致）
          store.clearConsumedDocs(sessionId);
          if (turn.error_message) {
            store.addSystemMessage(sessionId, 'error', turn.error_message);
          }
        })
        .catch(async (err: unknown) => {
          const store = useConversationStore.getState();
          store.setTurnActive(sessionId, false);
          // 提交未受理：本轮没有真正消费文档，撤销「已消费」标记（附件保留）
          store.clearPendingTurnFiles(sessionId);
          // 409：会话未在本节点 live（cold/让位中），REST 兜底不可用（F3.6）
          if (errorStatus(err) === 409) {
            store.addSystemMessage(sessionId, 'error', '会话未激活，请等待 WS 连接就绪后重试');
            return;
          }
          store.addSystemMessage(sessionId, 'error', (await extractErrorDetail(err)) ?? '提交失败');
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
