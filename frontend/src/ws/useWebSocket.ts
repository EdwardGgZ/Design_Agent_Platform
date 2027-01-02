// useWebSocket Hook（task 6.3）：封装连接生命周期，把服务端帧分发到
// conversationStore / wsStore；delta 帧走 StreamBuffer 批量 flush
// （50ms 或 384 字符，design D6）。

import { useCallback, useEffect, useMemo, useRef } from 'react';
import { getSession } from '../api/sessions';
import { requestSessionListRefresh } from '../hooks/useSessionList';
import { useAuthStore } from '../store/authStore';
import { useConversationStore } from '../store/conversationStore';
import { useSessionHandoffStore } from '../store/sessionHandoffStore';
import { useSessionStore } from '../store/sessionStore';
import { useTaskStore } from '../store/taskStore';
import { useUiStore } from '../store/uiStore';
import { useWsStore } from '../store/wsStore';
import { canConnectSession } from '../types/session';
import type { Session } from '../types/session';
import { isModelSwitchCommand } from '../utils/model';
import type { ApprovalReply, ServerFrame, WsStatus } from '../types/ws';
import {
  STREAM_FLUSH_CHAR_THRESHOLD,
  STREAM_FLUSH_INTERVAL_MS,
  BACKEND_FAILURE_CODES,
  BACKEND_FAILURE_LABELS,
  WS_ADMISSION_MESSAGES,
  WS_CLOSE_CODES,
  WS_CLOSE_MESSAGES,
  WS_READY_FALLBACK_MS,
} from '../utils/constants';
import { WebSocketClient, type WebSocketClientOptions } from './WebSocketClient';

/**
 * 证明「容器已在服务」的帧 —— 收到任一个即视会话就绪。
 * 兜底背景：容器 spawn 中后端 pump_ready 直接 return，不发 session_ready
 * （backend: turn.py::pump_ready 的 adapter=None 分支，就绪信号要等首条
 * 消息）。此时若死等 session_ready，前端会一直停在「接入中」。
 * 不含 pong/event（心跳与透传不代表就绪）与 error/turn_error（失败路径）。
 */
const READY_SIGNAL_FRAMES = new Set<ServerFrame['type']>([
  'session_ready',
  'delta',
  'tool_start',
  'tool_end',
  'turn_complete',
  'todo',
  'approval_request',
  'system',
  'model_switched',
  'turn_retrying',
  'busy',
]);

/** delta 批量 flush 缓冲：50ms 定时或 384 字符阈值先到先 flush。 */
class StreamBuffer {
  private buf = '';
  private turnIndex = -1;
  private timer: number | null = null;

  constructor(
    private readonly onFlush: (turnIndex: number, text: string) => void,
    private readonly onReplace: (turnIndex: number, text: string) => void,
  ) {}

  push(turnIndex: number, text: string): void {
    // 空增量直接忽略：oh 在工具调用之间可能发出空 assistant_delta（分段
    // 边界），不设 turnIndex 也不触发 flush，避免产生空文本助手消息
    // （渲染出孤立头像）。
    if (!text) return;
    if (this.turnIndex !== -1 && this.turnIndex !== turnIndex) {
      // 轮次切换：立即 flush 旧轮次
      this.flush();
    }
    this.turnIndex = turnIndex;
    this.buf += text;
    if (this.buf.length >= STREAM_FLUSH_CHAR_THRESHOLD) {
      this.flush();
      return;
    }
    if (this.timer === null) {
      this.timer = window.setTimeout(() => this.flush(), STREAM_FLUSH_INTERVAL_MS);
    }
  }

  flush(): void {
    if (this.timer !== null) {
      window.clearTimeout(this.timer);
      this.timer = null;
    }
    if (this.buf && this.turnIndex >= 0) {
      this.onFlush(this.turnIndex, this.buf);
    }
    this.buf = '';
  }

  /**
   * assistant_complete 最终覆盖：丢弃本轮未 flush 的增量（已被
   * 全文超集覆盖），用权威全文整体替换该轮次的助手文本。
   */
  replace(turnIndex: number, text: string): void {
    if (this.turnIndex !== -1 && this.turnIndex !== turnIndex) {
      // 缓冲里是其他轮次的增量：先正常 flush，不能丢
      this.flush();
    }
    if (this.timer !== null) {
      window.clearTimeout(this.timer);
      this.timer = null;
    }
    this.buf = '';
    this.turnIndex = -1;
    this.onReplace(turnIndex, text);
  }

  dispose(): void {
    this.flush();
  }
}

export interface UseWebSocketResult {
  status: WsStatus;
  reconnectAttempt: number;
  /** 自动重连进行中（BFCache 唤醒或网络抖动），UI 应隐藏「手动重试」按钮。 */
  reconnecting: boolean;
  submit: (text: string, permissionMode?: string, files?: string[]) => boolean;
  interrupt: () => boolean;
  approve: (requestId: string, allowed: boolean, reply?: ApprovalReply, answer?: string) => boolean;
  /** 达到最大重连次数后手动重试。 */
  retry: () => void;
  /** 额外帧监听（Terminal Mode 桥接用）。返回取消函数。 */
  addFrameListener: (listener: (frame: ServerFrame) => void) => () => void;
}

export function useWebSocket(sessionId: string | null): UseWebSocketResult {
  // 建连准入：GUIP 初始化完成后才建连（认证已从 API Key 迁移到 GUIP 身份）；
  // canConnectSession（resumable=false 或终态回退 → 不建连，状态翻转时自动断开）；
  // store 中暂无该会话时按旧行为放行（兼容直连场景）
  const guipReady = useAuthStore((s) => s.guipReady);
  const canConnect = useSessionStore((s) => {
    if (!sessionId) return false;
    const session = s.sessions[sessionId];
    return session ? canConnectSession(session) : true;
  });
  const status = useWsStore((s) => (sessionId ? (s.status[sessionId] ?? 'idle') : 'idle'));
  const reconnectAttempt = useWsStore((s) =>
    sessionId ? (s.reconnectAttempt[sessionId] ?? 0) : 0,
  );
  // 交接闸门：有「任何会话」（含当前会话自己）正在释放（deactivate
  // 未确认）时暂不建连。后端槽位在 deactivate 返回后才归还，抢跑会让新 WS
  // 撞上并发准入（QUOTA_EXCEEDED / CAPACITY_FULL）——用户侧即「一并发却报
  // 超并发」。含当前会话自己：切回「释放中」的会话时同样等闸门开，释放
  // 确认落地后 resume 走干净的 re-arm 路径。
  // 闸门带兜底超时，开闸后本 effect 重入并立即建连。
  const releasePending = useSessionHandoffStore((s) =>
    sessionId ? Object.keys(s.pending).length > 0 : false,
  );
  // 新建会话进行中（创建请求未落地）：新建语义是"切换到新会话"，此间同样
  // 不得建连 —— 否则旧会话在释放完成后会被本 effect 重新建连（cold + resume
  // → 后端 re-arm 重新占槽），把刚让出的并发槽位抢回去，创建请求随即撞准入。
  const creating = useSessionHandoffStore((s) => s.creating);
  const clientRef = useRef<WebSocketClient | null>(null);
  const listenersRef = useRef(new Set<(frame: ServerFrame) => void>());
  // 交接期间把本会话连接状态复位为 idle：不让上一轮残留状态（failed /
  // quota_exceeded 等）继续呈现，开闸后立即翻转 connecting → ready。
  useEffect(() => {
    if (!sessionId || !releasePending) return;
    useWsStore.getState().setStatus(sessionId, 'idle');
  }, [sessionId, releasePending]);
  /** 无操作驱逐后提交唤醒：暂存消息，session_ready 帧到达后补发（rehydrate 完成前连接静默）。 */
  const pendingTextRef = useRef<{ text: string; permissionMode?: string; files?: string[] } | null>(null);
  // 标记是否处于「重连中」，用于 recovered toast 的判定（仅真正恢复时提示）。
  const wasReconnectingRef = useRef(false);
  /** 就绪兜底定时器：通道已开但迟迟没有就绪信号时，到点按可用处理。 */
  const readyFallbackRef = useRef<number | null>(null);

  useEffect(() => {
    if (!sessionId || !guipReady || !canConnect || releasePending || creating) return;
    const sid = sessionId;
    // 注意：store 动作统一 getState() 现取现用，不在 effect 顶部快照

    // 同一次准入失败「error 帧 + close 码」只出一条提示（以 error 帧为准，F3.3）
    let admissionNotified = false;

    const clearReadyFallback = () => {
      if (readyFallbackRef.current !== null) {
        window.clearTimeout(readyFallbackRef.current);
        readyFallbackRef.current = null;
      }
    };

    /**
     * 落地为「会话就绪」：patch live（列表绿点）+ 连接状态置 ready。
     * 由 session_ready 帧、任何业务帧、或兜底定时器触发。
     */
    const promoteReady = () => {
      clearReadyFallback();
      const session = useSessionStore.getState().sessions[sid];
      if (session && session.status !== 'live') {
        useSessionStore.getState().patchSession(sid, { status: 'live' });
      }
      useWsStore.getState().setStatus(sid, 'ready');
    };

    /** 通道已开但无就绪信号：到点兜底（容器 spawn 中后端不发 session_ready）。 */
    const scheduleReadyFallback = () => {
      clearReadyFallback();
      readyFallbackRef.current = window.setTimeout(() => {
        readyFallbackRef.current = null;
        if (useWsStore.getState().status[sid] !== 'connecting') return;
        promoteReady();
        // 同步一次服务端权威状态：若后端其实还没 live，列表以服务端为准
        const s = useSessionStore.getState().sessions[sid];
        if (s?.session_type) requestSessionListRefresh(s.session_type);
      }, WS_READY_FALLBACK_MS);
    };

    /**
     * 快速就绪通道：onopen 即 WS 准入成功（会话已被后端受理、占槽/入队），
     * 此刻拉一次服务端权威状态 —— 返回 live 就当场落地为绿，不必死等
     * session_ready（容器 spawn 中后端不发该帧，要等首条消息，见兜底注释）。
     * 返回非 live（如恢复中）：保持接入中，由帧/兜底收尾。
     */
    const syncSessionStatus = async () => {
      try {
        const detail = await getSession(sid);
        useSessionStore.getState().patchSession(sid, detail as Partial<Session>);
        if (detail.status === 'live') promoteReady();
      } catch {
        // 404/网络错误：忽略，由 session_ready 帧或兜底定时器收尾
      }
    };

    const streamBuffer = new StreamBuffer(
      (turnIndex, text) => {
        useConversationStore.getState().appendAssistantText(sid, turnIndex, text);
      },
      (turnIndex, text) => {
        useConversationStore.getState().replaceAssistantText(sid, turnIndex, text);
      },
    );

    const handleFrame = (frame: ServerFrame) => {
      const conv = useConversationStore.getState();
      useWsStore.getState().markMessage(sid);
      // 就绪判定：session_ready 为主信号，其余业务帧为兜底（容器 spawn 中
      // 后端不发该帧）。二者统一走 promoteReady（patch live + 状态 ready）。
      if (READY_SIGNAL_FRAMES.has(frame.type)) promoteReady();
      switch (frame.type) {
        case 'session_ready': {
          // 触发列表刷新——旧会话可能已让位变 cold
          const session = useSessionStore.getState().sessions[sid];
          // 仅按确定能力域刷新：session 缺失时传 undefined 会拉全量会话，
          // 把其他域会话灌进列表（状态圆点随之串味）
          if (session?.session_type) requestSessionListRefresh(session.session_type);
          // 无操作驱逐唤醒：就绪后补发暂存消息（后端 pump_ready 转发本帧
          // 即容器已就绪；期间直发 submit 会被排队到就绪后才处理）
          const pending = pendingTextRef.current;
          if (pending) {
            pendingTextRef.current = null;
            clientRef.current?.submit(pending.text, pending.permissionMode, pending.files);
          }
          // 重连时会话可能仍有轮次在跑（后端 pump_ready 的 busy 分支据此发本帧）：
          // 恢复 turnActive 让停止按钮可用，否则前端以为空闲、无法中断该轮次；
          // 反之若后端明确空闲且本帧未补发暂存消息，说明断线瞬间乐观发出的
          // 轮次已结束或未送达，复位 turnActive 避免界面永久锁死在「生成中」。
          if (frame.turn_active) {
            useTaskStore.getState().startTask(sid);
            conv.setTurnActive(sid, true);
          } else if (!pending && conv.conversations[sid]?.turnActive) {
            useTaskStore.getState().rejectTask(sid);
            conv.setTurnActive(sid, false);
            conv.clearPendingTurnFiles(sid);
          }
          break;
        }
        case 'session_evicted':
          // 无操作驱逐通知（随后 close 4001 → status evicted，冻结自动重连）；
          // UI 提示统一在 handleStatus('evicted') 出，此处仅记录
          console.warn(`[ws] session evicted (${frame.reason ?? 'no_activity'})`);
          break;
        case 'delta':
          if (frame.final) {
            // final delta：权威全文覆写（assistant_complete 之后的契约），
            // complete 替换增量累积，避免重复拼接
            streamBuffer.replace(frame.turn_index, frame.text);
          } else {
            streamBuffer.push(frame.turn_index, frame.text);
          }
          break;
        case 'turn_complete': {
          streamBuffer.flush();
          conv.clearLastTurnFailed(sid);
          useTaskStore.getState().finishTask(sid, {
            turnIndex: frame.turn_index,
            status: frame.interrupted ? 'interrupted' : 'completed',
            hasArtifact: frame.has_artifact ?? false,
          });
          conv.completeTurn(sid, frame.turn_index, {
            interrupted: frame.interrupted,
            replayedText: frame.replayed ? frame.assistant_text : null,
            hasArtifact: frame.has_artifact ?? false,
            filename: frame.filename ?? null,
          });
          const turnMessages = (
            useConversationStore.getState().conversations[sid]?.messages ?? []
          ).filter((m) => m.turnIndex === frame.turn_index);
          // 仅调过生成/写入类工具却未产出页面时才提示继续；纯识图/读文件/解析文档等只读轮次不误报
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
          if (
            !frame.interrupted &&
            !(frame.has_artifact ?? false) &&
            usedBuildToolsThisTurn &&
            !askedQuestionThisTurn
          ) {
            conv.addSystemMessage(
              sid,
              'warning',
              '本轮未生成页面产物，如需继续生成请输入「继续」',
            );
          }
          useWsStore.getState().setLastTurnIndex(sid, frame.turn_index);
          // 轮次计数同步到会话卡片
          // 本轮结束：移除本轮已随 submit 注入的需求文档，附件不再残留在输入框
          // （重放的轮次没有消费记录，clearConsumedDocs 为 no-op）
          conv.clearConsumedDocs(sid);
          const session = useSessionStore.getState().sessions[sid];
          if (session && session.turn_count <= frame.turn_index) {
            useSessionStore.getState().patchSession(sid, {
              turn_count: frame.turn_index + 1,
              last_active_at: new Date().toISOString(),
            });
          }
          // 轮次结束（正常完成或用户中断）即时清除 busy：busy 只随服务端列表
          // 刷新增减，手动「中断当前轮次」后本地 turnActive 已归位、busy 却滞后
          // 残留 true → 下一次「切换会话」会据此误弹「确认中止会话」。turn_complete
          // 是全局终态帧，收到即代表该会话此刻无轮次在跑（任何标签页都不再 busy）。
          if (useSessionStore.getState().sessions[sid]?.busy) {
            useSessionStore.getState().patchSession(sid, { busy: false });
          }
          break;
        }
        case 'tool_start':
          // 工具开始 = 前一段助手文本已完结：主动结束该轮流式状态（见
          // conversationStore.endTurnStreaming 注释），避免光标残留
          streamBuffer.flush();
          conv.endTurnStreaming(sid, frame.turn_index);
          conv.addToolStart(sid, frame.turn_index, frame.tool_name ?? 'unknown', frame.tool_input);
          break;
        case 'tool_end':
          conv.addToolEnd(
            sid,
            frame.turn_index,
            frame.tool_name ?? 'unknown',
            frame.output,
            frame.is_error ?? false,
          );
          break;
        case 'todo':
          conv.setTodo(sid, frame.todo_markdown ?? '');
          break;
        case 'approval_request': {
          // question 类（ask_user_question）是智能体向用户提问：以卡片形式
          // 进入消息流，与权限策略无关、不受 capabilities.approvals 限制；
          // 其余 permission/edit_diff 类同样以卡片形式进入消息流（full_auto 豁免，
          // 后端自动处理不发帧；policy 缺失时保守按交互审批处理）。
          const session = useSessionStore.getState().sessions[sid];
          const isQuestion = frame.modal?.kind === 'question';
          if (isQuestion) {
            conv.addQuestion(sid, frame);
          } else if (frame.modal && session?.permission_policy !== 'full_auto') {
            conv.addApproval(sid, frame);
          }
          break;
        }
        case 'question_auto_answered': {
          // 全自动模式：等待用户超过阈值后后端已代答，轮次继续 —— 只把卡片
          // 置为已答复并回显自动答案，不走 turn_error（否则误标轮次失败）。
          if (frame.request_id) {
            conv.markQuestionAnswered(sid, frame.request_id, frame.answer);
          }
          break;
        }
        case 'system':
          // 后端命令回执（/model 用法错误、未知模型等）：消息流展示。
          // 切换成功走 model_switched（静默），不在此处插入消息。
          // 命令类终态帧同时解除模型切换中的入口禁用（失败路径也在此列）。
          useUiStore.getState().setModelSwitching(false);
          conv.addSystemMessage(sid, 'info', frame.message);
          break;
        case 'context_recovered':
          // 中断上下文已接回（后端在本轮提交前注入了续接叙述）：只留一条提示，
          // 内部指令本身不进对话流。续接叙述首句固定包含「上下文续接提示」，
          // 与模型回复内容区分开。
          conv.addSystemMessage(sid, 'info', '已接续上一轮未完成的任务（平台已回灌中断上下文）');
          break;
        case 'turn_retrying':
          // 本轮自动重试（模型空回复→后端催答）：非终态，保持 turnActive，
          // 只在消息流给一条轻提示，避免用户误以为卡住而刷新页面。
          conv.addSystemMessage(sid, 'warning', frame.message);
          break;
        case 'model_switched':
          // 模型切换确认（静默）：仅校正下拉显示态，不进消息流、不打断用户。
          useUiStore.getState().setModelSwitching(false);
          useUiStore.getState().setSelectedModel(frame.model);
          // 回写会话实际模型：sessionStore.model 是「切换会话时下拉显示什么」
          // 的真相来源，不回写会导致切走再切回时又显示旧模型。
          useSessionStore.getState().patchSession(sid, { model: frame.model });
          break;
        case 'busy': {
          // 提交被后端拒绝（上一轮 turn_task 尚未收尾）：回滚 submit 时的乐观
          // turnActive，否则输入区会永久停留在「轮次执行中」，只能刷新页面恢复。
          const ui = useUiStore.getState();
          // 模型切换被后端 busy 拒绝（如另一处已在切换 / 会话仍在重建）：
          // 必须回滚下拉的乐观更新（含 localStorage），否则显示态与后端实际
          // 使用的模型永久不一致，且刷新后仍错（localStorage 已持久化新值）。
          if (ui.modelSwitching) ui.setSelectedModel(ui.modelSwitchPrev);
          ui.setModelSwitching(false);
          useTaskStore.getState().rejectTask(sid);
          conv.setTurnActive(sid, false);
          // 本轮未被受理：撤回「已消费」标记，避免下一轮完成时误删这些附件
          conv.clearPendingTurnFiles(sid);
          conv.addSystemMessage(sid, 'warning', '当前有轮次正在执行，请等待完成');
          break;
        }
        case 'error': {
          // F3.3 契约优先：按 code 查准入文案映射，message 原文仅入 console 调试；
          // 命中时打一次性标志，随后的 close 码处理发现已消费则跳过
          const admissionMsg = frame.code ? WS_ADMISSION_MESSAGES[frame.code] : undefined;
          if (admissionMsg) {
            admissionNotified = true;
            console.warn(`[ws] admission error ${frame.code}:`, frame.message);
            conv.addSystemMessage(sid, 'error', admissionMsg);
            // SESSION_COLD：resume=false 被拒（后端提示「请先调用 /activate」）。
            // 把本地状态标记为 cold，使后续自动重连携带 resume=true，由后端 rehydrate 唤醒。
            if (frame.code === 'SESSION_COLD') {
              const session = useSessionStore.getState().sessions[sid];
              if (session && session.status !== 'cold') {
                useSessionStore.getState().patchSession(sid, { status: 'cold' });
              }
            } else if (
              frame.code === 'QUOTA_EXCEEDED' ||
              frame.code === 'TENANT_QUOTA_EXCEEDED' ||
              frame.code === 'CAPACITY_FULL' ||
              frame.code === 'SESSION_UNAVAILABLE'
            ) {
              // 准入拒绝（非 COLD）：后端随后 close(3001)。3001 默认语义是
              // SESSION_COLD 自动重连 —— 先标记终结态，使后续关闭只提示一次、
              // 不再自动向后端发起连接请求（切换会话时旧容器未释放会反复
              // 触发该拒绝 → 连续弹窗）。
              clientRef.current?.rejectAdmission(
                frame.code === 'CAPACITY_FULL'
                  ? WS_CLOSE_CODES.CAPACITY_FULL
                  : WS_CLOSE_CODES.QUOTA_EXCEEDED,
              );
            }
          } else if (frame.code && BACKEND_FAILURE_CODES.has(frame.code)) {
            // 后端业务错误码（BACKEND_START_FAILED / RECOVERY_FAILED）：code 映射
            // 中文标签后展示，并上抛到 toast（error 状态 → UI toast 接线）。
            const label = BACKEND_FAILURE_LABELS[frame.code] ?? frame.code;
            const text = `${label}${frame.message ? `：${frame.message}` : ''}`;
            conv.addSystemMessage(sid, 'error', text);
            useUiStore.getState().showToast({
              id: 'ws-backend-error',
              level: 'error',
              message: `后端错误：${frame.code}`,
              detail: frame.message,
              sticky: true,
            });
          } else {
            // 无 code 的 error 都是提交阶段的拒绝（附件不满足要求 / 报文非法 /
            // 会话已释放）：本轮未被受理，必须回滚 submit 时的乐观 turnActive，
            // 否则输入区永久停在「轮次执行中」，与 busy 分支同理。
            useTaskStore.getState().rejectTask(sid);
            conv.setTurnActive(sid, false);
            conv.clearPendingTurnFiles(sid);
            conv.addSystemMessage(sid, 'error', frame.message);
          }
          break;
        }
        case 'turn_error': {
          streamBuffer.flush();
          // 终态帧：解除模型切换中的入口禁用（保险路径，切换失败也走此解除）
          useUiStore.getState().setModelSwitching(false);
          // 崩溃/异常收尾：running 工具标记 error（无 result 事件收尾）
          if (frame.turn_index != null) conv.failRunningTools(sid, frame.turn_index);
          useTaskStore.getState().finishTask(sid, {
            turnIndex: frame.turn_index,
            status: 'failed',
            hasArtifact: frame.has_artifact ?? false,
            error: frame.message,
          });
          conv.addSystemMessage(sid, 'error', frame.message);
          conv.setTurnActive(sid, false);
          // 失败轮记录待重试 prompt（输入栏上方出现「编辑重试」）
          conv.markLastTurnFailed(sid);
          // 崩溃发生在文件已写入之后时，后端仍登记产物并在 turn_error
          // 帧携带 has_artifact —— 标记该轮 assistant 消息，预览立即出现。
          if (frame.has_artifact && frame.turn_index != null) {
            conv.markTurnArtifact(sid, frame.turn_index);
          }
          // 审批超时优先按结构化 code 判定（后端已下发 code=approval_timeout）；
          // 文案匹配仅作无 code 旧后端的回退，待后端全量升级后可移除
          const approvalTimeout =
            frame.code === 'approval_timeout' ||
            (frame.code === undefined &&
              (frame.message.includes('approval') || frame.message.includes('审批')));
          if (approvalTimeout) {
            // 审批卡片与提问卡片一并置为超时，避免悬挂在可交互状态
            conv.markApprovalsTimeout(sid);
            conv.markQuestionsTimeout(sid);
          }
          break;
        }
        case 'pong':
        case 'event':
          break;
      }
      for (const listener of listenersRef.current) listener(frame);
    };

    const handleStatus: WebSocketClientOptions['onStatus'] = (next, detail) => {
      // onopen ≠ 会话就绪：cold 会话在通道建立后还要等后端 rehydrate
      // （数十秒），期间只有 session_ready 帧才代表可交互（WebSocketClient
      // 注释同）。此前 onopen 即报 ready，UI 立刻退出「接入中」（列表黄点
      // 消失、唤醒提示消失），而绿点要等 session_ready —— 中间露出灰点空白。
      // 故：会话尚未 live 时，ready 降级为 connecting，直到 session_ready 帧。
      const sessionLive = useSessionStore.getState().sessions[sid]?.status === 'live';
      const deferred = next === 'ready' && !sessionLive;
      const status: WsStatus = deferred ? 'connecting' : next;
      useWsStore.getState().setStatus(sid, status);
      // 通道已开但会话未就绪 → 拉服务端权威状态快速确认 + 排就绪兜底；
      // 任何其它状态（含终态与重连）都清掉上一轮的兜底定时器。
      if (deferred) {
        void syncSessionStatus();
        scheduleReadyFallback();
      } else {
        clearReadyFallback();
      }
      if (detail?.attempt !== undefined) {
        useWsStore.getState().setReconnectAttempt(sid, detail.attempt);
      }

      // 重连 toast 的生命周期与「是否仍在重连」严格绑定：只要状态不是
      // reconnecting，就说明重连已结束（成功 / 耗尽失败 / 被终结 / 连接被拆除），
      // 必须收起这条 sticky 提示。
      // 关键场景：关闭会话（DELETE 先拆掉后端连接 → 前端 effect 清理 dispose）
      // 之后不会再有 ready/failed —— 只在 ready/failed 里 dismiss 会让提示
      // 永久挂在页面上，而实际已无任何连接在重连。
      if (next !== 'reconnecting') {
        useUiStore.getState().dismissToast('ws-reconnect');
      }
      // 连接状态 → 瞬时 toast 接线（reconnecting / recovered）。
      if (next === 'reconnecting') {
        wasReconnectingRef.current = true;
        useUiStore.getState().showToast({
          id: 'ws-reconnect',
          level: 'info',
          message: '连接中断，正在重新连接…',
          detail: '正在尝试重连，请稍后',
          spinner: true,
          sticky: true,
          closable: false,
        });
      } else if (status === 'ready') {
        if (wasReconnectingRef.current) {
          wasReconnectingRef.current = false;
          useUiStore.getState().showToast({
            id: 'ws-recovered',
            level: 'success',
            message: '连接已恢复',
            duration: 3000,
            closable: false,
            });
        }
      } else if (next === 'failed') {
        // 重连耗尽：后端错误码已由 error 帧单独提示；此处处理唤醒失败的暂存消息。
        // 唤醒失败：丢弃暂存消息，避免幽灵消息（失败提示已由 error 帧/横幅覆盖）
        if (pendingTextRef.current) {
          pendingTextRef.current = null;
          useConversationStore
            .getState()
            .addSystemMessage(sid, 'error', '会话唤醒失败，消息未发送，请重试');
        }
      } else if (next === 'evicted') {
        // 会话已释放（无操作驱逐 / 崩溃与超时收敛后的 COLD 收尾，二者同为
        // 4001）：本地同步标记 cold，使提交唤醒时 getResume()=true 直接 resume；
        // 自动重连冻结在 WebSocketClient 4001 分支处理，提交时由 wake() 解除。
        // 文案不写"长时间无操作"——崩溃/超时收敛走的也是这条分支。
        useSessionStore.getState().patchSession(sid, { status: 'cold' });
        useConversationStore.getState().addSystemMessage(
          sid,
          'info',
          '会话已释放（容器已归还，上下文已存档）。发送消息将自动唤醒，冷启动约需数十秒。',
        );
      }
      if (next === 'auth_failed') {
        // 认证已迁移到 GUIP 身份：无重认证概念，横幅提示由平台兜底
        useUiStore
          .getState()
          .showBanner('error', WS_CLOSE_MESSAGES[WS_CLOSE_CODES.AUTH_FAILED] ?? '认证失败，请重新登录');
      } else if (next === 'session_closed') {
        useSessionStore.getState().patchSession(sid, { status: 'closed' });
      } else if (next === 'session_not_found') {
        useUiStore.getState().showBanner('error', WS_CLOSE_MESSAGES[4404]);
        useSessionStore.getState().removeSession(sid);
      } else if (next === 'rate_limited') {
        useUiStore.getState().showBanner('warning', '连接已被限流，60 秒后自动重试');
      } else if (next === 'quota_exceeded') {
        // 4430：不自动重连；error 帧已出提示则去重
        if (!admissionNotified) {
          useUiStore.getState().showBanner('warning', WS_ADMISSION_MESSAGES.TENANT_QUOTA_EXCEEDED);
        }
        admissionNotified = false;
      } else if (next === 'failed' && detail?.closeCode === WS_CLOSE_CODES.CAPACITY_FULL) {
        // 容量满一次性提示（error 帧已提示则去重）：不再自动重连，稍后手动重试
        if (!admissionNotified) {
          useUiStore.getState().showBanner('warning', WS_ADMISSION_MESSAGES.CAPACITY_FULL);
        }
        admissionNotified = false;
      } else if (next === 'failed' && detail?.closeCode === WS_CLOSE_CODES.SERVER_ERROR) {
        if (!admissionNotified) {
          useUiStore.getState().showBanner('error', WS_ADMISSION_MESSAGES.SESSION_UNAVAILABLE);
        }
        admissionNotified = false;
      }
    };

    const client = new WebSocketClient({
      sessionId: sid,
      getLastTurnIndex: () => useWsStore.getState().lastTurnIndex[sid] ?? null,
      getLoginName: () => useAuthStore.getState().guipUser?.loginName ?? null,
      // COLD 会话恢复：resume=true 唤醒（每次重连现取，patch 为 cold 后自动生效）
      getResume: () => useSessionStore.getState().sessions[sid]?.status === 'cold',
      // 交接闸门下沉到客户端：任一会话正在释放（槽位未归还）或新建会话进行中
      // 时，本次（重）连延后重试。必须在这里拦——客户端的自动重连（网络抖动
      // 退避、SESSION_COLD 3001、探测判死 forceReconnect）都不经过上面的 effect，
      // 只在 effect 上挂闸门拦不住，它会抢回槽位导致新会话撞准入（误报超并发）。
      canConnect: () => {
        const handoff = useSessionHandoffStore.getState();
        return !handoff.creating && Object.keys(handoff.pending).length === 0;
      },
      onFrame: handleFrame,
      onStatus: handleStatus,
    });
    clientRef.current = client;
    client.connect();

    // Change3（BFCache/后台恢复探测）：页面进入 Back-Forward Cache 时
    // 浏览器杀死 WS 且不触发 onclose —— 恢复后假 OPEN 连接黑洞消息。
    // pageshow(persisted)/visibilitychange(visible)/online 主动探测，
    // 死连接立即重建（详见 WebSocketClient.probeOrReconnect）。
    const probe = () => clientRef.current?.probeOrReconnect();
    const onPageshow = (e: PageTransitionEvent) => {
      if (e.persisted) probe();
    };
    const onVisibility = () => {
      if (document.visibilityState === 'visible') probe();
    };
    window.addEventListener('pageshow', onPageshow);
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('online', probe);

    return () => {
      window.removeEventListener('pageshow', onPageshow);
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('online', probe);
      streamBuffer.dispose();
      client.dispose();
      clearReadyFallback();
      clientRef.current = null;
      pendingTextRef.current = null;
      // 连接已被拆除（切会话 / 关闭会话 / 新建交接 / 闸门关闭）：重连相关的
      // 瞬时状态一并归零，避免残留提示与跨会话误报「连接已恢复」。
      wasReconnectingRef.current = false;
      useUiStore.getState().dismissToast('ws-reconnect');
      useWsStore.getState().setStatus(sid, 'idle');
    };
  }, [sessionId, guipReady, canConnect, releasePending, creating]);

  const submit = useCallback(
    (text: string, permissionMode?: string, files?: string[]): boolean => {
      if (!sessionId) return false;
      const conv = useConversationStore.getState();
      // /model 切换命令（下拉通道与手动输入通道共用此入口）：锁定切换入口并
      // 记录回滚点 —— 后端切换期间 _busy=True（跨网关切换还会杀进程 + rehydrate），
      // 此刻的提交会被 busy 拒绝，而消息已在本地乐观回显且不会回滚，
      // 因此切换期间禁用输入优于让用户丢消息。
      const beginModelSwitch = () => {
        const ui = useUiStore.getState();
        ui.setModelSwitchPrev(ui.selectedModel);
        ui.setModelSwitching(true);
      };
      // 无操作驱逐冻结态：提交即唤醒——暂存消息，wake() 重连（会话已 COLD，
      // resume=true 直达 rehydrate），session_ready 帧到达后补发。
      if (useWsStore.getState().status[sessionId] === 'evicted') {
        pendingTextRef.current = { text, permissionMode, files };
        clientRef.current?.wake();
        // 命令类不落用户消息（否则后端拦截命令后本地留下一条无回应的消息）
        if (isModelSwitchCommand(text)) beginModelSwitch();
        else conv.addUserMessage(sessionId, text);
        conv.pushInputHistory(sessionId, text);
        return true;
      }
      const ok = clientRef.current?.submit(text, permissionMode, files) ?? false;
      if (ok) {
        if (isModelSwitchCommand(text)) beginModelSwitch();
        else conv.addUserMessage(sessionId, text);
        conv.pushInputHistory(sessionId, text);
      }
      return ok;
    },
    [sessionId],
  );

  const interrupt = useCallback((): boolean => {
    return clientRef.current?.interrupt() ?? false;
  }, []);

  const approve = useCallback(
    (requestId: string, allowed: boolean, reply?: ApprovalReply, answer?: string): boolean => {
      if (!sessionId) return false;
      const ok = clientRef.current?.approve(requestId, allowed, reply, answer) ?? false;
      if (ok) {
        const conv = useConversationStore.getState();
        // 审批卡片：提交成功即标记决策结果（once/always 视为批准，reject 为拒绝）
        if (reply === 'once' || reply === 'always' || reply === 'reject') {
          conv.markApprovalResolved(
            sessionId,
            requestId,
            allowed ? 'approved' : 'rejected',
            reply,
          );
        }
        // 提问卡片：提交成功即标记已答（无匹配卡片则无副作用）
        conv.markQuestionAnswered(sessionId, requestId, answer);
      }
      return ok;
    },
    [sessionId],
  );

  const retry = useCallback(() => {
    clientRef.current?.retry();
  }, []);

  const addFrameListener = useCallback((listener: (frame: ServerFrame) => void) => {
    listenersRef.current.add(listener);
    return () => listenersRef.current.delete(listener);
  }, []);

  return useMemo(
    () => ({
      status,
      reconnectAttempt,
      reconnecting: status === 'reconnecting' || status === 'connecting',
      submit,
      interrupt,
      approve,
      retry,
      addFrameListener,
    }),
    [status, reconnectAttempt, submit, interrupt, approve, retry, addFrameListener],
  );
}
