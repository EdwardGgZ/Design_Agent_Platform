// 对话状态：按会话维度存放消息列表、轮次状态、TODO、待处理审批。
// 流式 delta 的批量 flush 缓冲由 ws/useWebSocket 的 StreamBuffer 处理，
// flush 时调用这里的 appendAssistantText。

import { create } from 'zustand';
import { isBlankText } from '../utils/text';
import type { ToolEventResponse, TurnResponse, UploadDocResponse } from '../types/api';
import type { ApprovalRequestFrame } from '../types/ws';
import type {
  ApprovalDecision,
  ApprovalStatus,
  Message,
  ToolCall,
} from '../types/conversation';

export interface ConversationState {
  messages: Message[];
  /** 当前是否有轮次执行中（禁用/启用输入栏）。 */
  turnActive: boolean;
  /** 已收藏产物的轮次索引（升序）。数据源为后端轮次行 saved_at：
   * 历史回显（hydrateHistory）一次性填充；实时收藏后由 setTurnSaved 增量更新。 */
  savedTurns: number[];
  todoMarkdown: string;
  /** 输入历史（上下箭头导航，chat 与 terminal 共享）。 */
  inputHistory: string[];
  /** 历史回显完成时刻（F2.1：切走再切回不重复拉）；null 表示未 hydrate 过。 */
  hydratedAt: number | null;
  /** 最近一轮失败（turn_error / 超时 / 桥接断开）：失败的用户消息 id + 原文（编辑重试用）。 */
  lastFailed: { msgId: string; prompt: string } | null;
  /** 输入栏预填请求（nonce 单调递增，InputBar 按 nonce 变化填入并聚焦）。 */
  editRetry: { text: string; nonce: number } | null;
  /** 已上传的需求说明文档（read-document 解析后的元数据），随每次提交注入 agent。 */
  uploadedDocs: UploadDocResponse[];
  /**
   * 本轮已随 submit 提交、待轮次结束后从 uploadedDocs 移除的文档路径。
   * 语义是「已被本轮消费」：轮次执行中新增上传的文档不在此列，
   * 因而会保留到下一轮（用户显然是下一轮才要用）。
   */
  pendingTurnFiles: string[];
}

const emptyConversation = (): ConversationState => ({
  messages: [],
  turnActive: false,
  savedTurns: [],
  todoMarkdown: '',
  inputHistory: [],
  hydratedAt: null,
  lastFailed: null,
  editRetry: null,
  uploadedDocs: [],
  pendingTurnFiles: [],
});

let messageSeq = 0;
const nextMessageId = () => `m${Date.now().toString(36)}-${++messageSeq}`;

interface ConversationStoreState {
  /** session_id -> ConversationState */
  conversations: Record<string, ConversationState>;
  addUserMessage: (sid: string, text: string) => void;
  /** 追加流式文本到当前轮次的助手消息（无则创建）。 */
  appendAssistantText: (sid: string, turnIndex: number, text: string) => void;
  /** 用权威全文整体替换当前轮次助手消息（assistant_complete 覆盖语义，P0-1）。 */
  replaceAssistantText: (sid: string, turnIndex: number, text: string) => void;
  /** 轮次完成：结束流式状态；replayed 补发时若无消息则用 assistant_text 创建。 */
  completeTurn: (
    sid: string,
    turnIndex: number,
    opts?: {
      interrupted?: boolean;
      replayedText?: string | null;
      hasArtifact?: boolean;
      /** 产物真实文件名（仅展示用；定位仍按会话 + 轮次）。 */
      filename?: string | null;
    },
  ) => void;
  addToolStart: (sid: string, turnIndex: number, toolName: string, input: Record<string, unknown> | null) => void;
  /** 结束某轮次所有仍处于流式（streaming）的助手消息（工具开始前调用）。 */
  endTurnStreaming: (sid: string, turnIndex: number) => void;
  /**
   * 轮次异常收尾：把该轮所有仍 running 的工具卡片标记为 error。
   * 运行中被中断/崩溃的工具没有 result 事件，无法判 success，但绝不能留
   * running（否则永远显示「执行中」）。产品语义要求中断步骤显示失败。
   */
  failRunningTools: (sid: string, turnIndex: number) => void;
  /** 中止当前轮次并就地收尾（含「轮次已中断」提示），用于确认「继续中止」场景。 */
  abortActiveTurn: (sid: string) => void;
  addToolEnd: (sid: string, turnIndex: number, toolName: string, output: string | null, isError: boolean) => void;
  setTodo: (sid: string, markdown: string) => void;
  /** 智能体提问 → 以卡片形式插入消息流（去重：同 request_id 忽略）。 */
  addQuestion: (sid: string, frame: ApprovalRequestFrame) => void;
  /** 用户已回答：卡片状态置为 answered（无匹配则无副作用）。 */
  markQuestionAnswered: (sid: string, requestId: string, answer?: string) => void;
  /** 审批超时/轮次结束：把待回答的问题卡片全部置为 timeout。 */
  markQuestionsTimeout: (sid: string) => void;
  /** 权限/编辑审批 → 以卡片形式插入消息流（去重：同 request_id 忽略）。 */
  addApproval: (sid: string, frame: ApprovalRequestFrame) => void;
  /** 用户已决策：卡片状态置为 approved/rejected（无匹配则无副作用）。 */
  markApprovalResolved: (sid: string, requestId: string, status: ApprovalStatus, decision?: ApprovalDecision) => void;
  /** 审批超时/轮次结束：把该会话 pending 的审批卡片全部置为 timeout。 */
  markApprovalsTimeout: (sid: string) => void;
  addSystemMessage: (sid: string, level: 'info' | 'warning' | 'error', text: string) => void;
  /** 轮次历史回显（F2.3）：整体替换 messages（前提本地为空）并打 hydratedAt 标记。 */
  hydrateHistory: (sid: string, turns: TurnResponse[]) => void;
  setTurnActive: (sid: string, active: boolean) => void;
  pushInputHistory: (sid: string, text: string) => void;
  /** 记录上传成功的需求文档（同名覆盖）。 */
  addUploadedDoc: (sid: string, doc: UploadDocResponse) => void;
  /** 删除已上传需求文档（前端状态；实际文件删除走后端 REST）。 */
  removeUploadedDoc: (sid: string, path: string) => void;
  /** 记录本轮随 submit 提交的文档路径（轮次结束后据此清理输入框附件）。 */
  markTurnFiles: (sid: string, paths: string[]) => void;
  /**
   * 轮次正常结束（turn_complete，含中断）：移除本轮已消费的文档，
   * 附件不再残留在输入框。仅清前端状态，不删服务端源文件。
   */
  clearConsumedDocs: (sid: string) => void;
  /** 提交被后端拒绝（busy）：本轮未真正开始，撤销「已消费」标记（不动附件）。 */
  clearPendingTurnFiles: (sid: string) => void;
  /** 最近一轮失败：取最后一条用户消息文本为待重试 prompt。 */
  markLastTurnFailed: (sid: string) => void;
  /** 新一轮开始/完成：清除失败标记。 */
  clearLastTurnFailed: (sid: string) => void;
  /** H6：崩溃轮次后端仍登记产物 —— turn_error 携带 has_artifact 时标记该轮消息。 */
  markTurnArtifact: (sid: string, turnIndex: number) => void;
  /** 收藏标记更新（收藏/取消收藏后同步前端状态，收藏按钮亮/灭）。 */
  setTurnSaved: (sid: string, turnIndex: number, saved: boolean) => void;
  /** 「编辑重试」：把失败轮的 prompt 预填进输入栏（nonce 触发 InputBar 捕获）。 */
  requestEditRetry: (sid: string) => void;
  clearMessages: (sid: string) => void;
  removeConversation: (sid: string) => void;
}

function withConversation(
  state: ConversationStoreState,
  sid: string,
  mutate: (conv: ConversationState) => ConversationState,
): Pick<ConversationStoreState, 'conversations'> {
  const conv = state.conversations[sid] ?? emptyConversation();
  return { conversations: { ...state.conversations, [sid]: mutate(conv) } };
}

/**
 * 把后端 turn_events 序列配对成工具卡片（与实时 WS 路径同构）。
 *
 * call 开一张卡（running），紧随的 result 闭合它（success/error）；轮次中断
 * 或崩溃会留下「已发起但无结果」的 call —— 收尾统一标记为 unknown，绝不能
 * 留 running，否则历史回显里会永远显示执行中的转圈动画。
 */
function pairToolEvents(
  events: ToolEventResponse[],
  turnIndex: number,
  createdAt: number,
): ToolCall[] {
  const calls: ToolCall[] = [];
  for (const ev of events) {
    if (ev.kind === 'call') {
      calls.push({
        id: nextMessageId(),
        toolName: ev.tool_name,
        input: ev.payload?.input ?? null,
        output: null,
        status: 'running',
        turnIndex,
        startedAt: createdAt,
      });
      continue;
    }
    // omitted（单轮事件超上界的省略占位）等非 result 事件不参与配对
    if (ev.kind !== 'result') continue;
    // 优先闭合同名的未配对卡，否则闭合最近的任意未配对卡
    const open = [...calls].reverse();
    const target =
      open.find((c) => c.status === 'running' && c.toolName === ev.tool_name) ??
      open.find((c) => c.status === 'running');
    if (target) {
      target.status = ev.is_error ? 'error' : 'success';
      target.output = ev.payload?.output ?? null;
    }
  }
  for (const c of calls) {
    if (c.status === 'running') {
      c.status = 'unknown';
      c.output = '未返回结果（轮次中断或异常终止）';
    }
  }
  return calls;
}

export const useConversationStore = create<ConversationStoreState>((set) => ({
  conversations: {},

  addUserMessage: (sid, text) =>
    set((state) =>
      withConversation(state, sid, (conv) => ({
        ...conv,
        turnActive: true,
        messages: [
          ...conv.messages,
          {
            kind: 'user',
            id: nextMessageId(),
            text,
            turnIndex: -1,
            createdAt: Date.now(),
          },
        ],
      })),
    ),

  // TODO(C3, won't-fix-now): 每次 flush 复制全量消息数组 + 尾部线性扫描，
  // 消息数千条时 O(n)×20 次/秒；虚拟滚动已隔离渲染成本，当前量级无感知。
  // 若未来支持超长会话，可把「流式中的最后一条助手消息」拆到独立字段，
  // 完成时再并入 messages。详见 CODE_REVIEW_REPORT.md C3。
  appendAssistantText: (sid, turnIndex, text) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        // 空/纯空白增量（oh 工具调用间的空 assistant_delta，或只有空格/换行的
        // 输出）直接忽略：不追加、不创建空消息，避免渲染出只有头像没有正文的
        // 孤立助手消息（最终由 replaceAssistantText 的权威全文兜底删除）。
        if (isBlankText(text)) return conv;
        const messages = [...conv.messages];
        // 找当前轮次仍在流式的助手消息（从尾部找）
        for (let i = messages.length - 1; i >= 0; i--) {
          const m = messages[i];
          if (m.kind === 'assistant' && m.turnIndex === turnIndex && m.streaming) {
            messages[i] = { ...m, text: m.text + text };
            return { ...conv, messages };
          }
        }
        messages.push({
          kind: 'assistant',
          id: nextMessageId(),
          text,
          streaming: true,
          hasArtifact: false,
          turnIndex,
          createdAt: Date.now(),
        });
        return { ...conv, messages };
      }),
    ),

  // assistant_complete 最终覆盖：全文替换而非拼接，抗 WS 丢帧/重发重复。
  // 同时终止本条消息的流式状态（streaming→false）：同一轮次内一条完整
  // assistant 输出可以有多段（如「先说明再调工具再总结」），若不让本条
  // 完结，后续 assistant 消息的 delta 会被拼接进本条、其 complete 全文
  // 又会把本条覆盖 —— 中间消息丢失、工具卡片错位（时间顺序被打乱）。
  replaceAssistantText: (sid, turnIndex, text) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        // 定位当前轮次仍处于流式的助手消息（final 覆盖的是这一段）
        let streamIdx = -1;
        for (let i = conv.messages.length - 1; i >= 0; i--) {
          const m = conv.messages[i];
          if (m.kind === 'assistant' && m.turnIndex === turnIndex && m.streaming) {
            streamIdx = i;
            break;
          }
        }
        // 权威全文为空白（模型本段没有实质输出，或只输出了空格/换行/全角空格）：
        // 从消息列表彻底移除该条 —— 不留空白气泡、不留孤立头像；
        // 刷新与历史回显也不会再出现。
        if (isBlankText(text)) {
          if (streamIdx === -1) return conv;
          const streamMsg = conv.messages[streamIdx];
          // 异常兜底：本地已有真实正文而 final 为空时保留已渲染内容，仅结束流式
          if (streamMsg.kind === 'assistant' && !isBlankText(streamMsg.text)) {
            const messages = [...conv.messages];
            messages[streamIdx] = { ...streamMsg, streaming: false };
            return { ...conv, messages };
          }
          return {
            ...conv,
            messages: conv.messages.filter((_, i) => i !== streamIdx),
          };
        }
        const messages = [...conv.messages];
        for (let i = messages.length - 1; i >= 0; i--) {
          const m = messages[i];
          if (m.kind === 'assistant' && m.turnIndex === turnIndex && m.streaming) {
            messages[i] = { ...m, text, streaming: false };
            return { ...conv, messages };
          }
        }
        // 本条 delta 尚未 flush（<384 字符/50ms 内）就收到 complete：
        // 权威全文直接建一条已完结的消息，位置即当前时间点。
        messages.push({
          kind: 'assistant',
          id: nextMessageId(),
          text,
          streaming: false,
          hasArtifact: false,
          turnIndex,
          createdAt: Date.now(),
        });
        return { ...conv, messages };
      }),
    ),

  completeTurn: (sid, turnIndex, opts) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        const messages = [...conv.messages];
        // 轮次结束：该轮次仍未回答的问题卡片置为 timeout（提问已失效，
        // 避免卡片悬挂在可交互状态）。
        for (let i = 0; i < messages.length; i++) {
          const m = messages[i];
          if (m.kind === 'question' && m.turnIndex === turnIndex && m.status === 'pending') {
            messages[i] = { ...m, status: 'timeout' };
          }
          // 审批卡片同理：轮次结束即审批周期关闭，pending 置为 timeout
          if (m.kind === 'approval' && m.turnIndex === turnIndex && m.status === 'pending') {
            messages[i] = { ...m, status: 'timeout' };
          }
        }
        let found = false;
        for (let i = messages.length - 1; i >= 0; i--) {
          const m = messages[i];
          if (m.kind === 'assistant' && m.turnIndex === turnIndex) {
            messages[i] = {
              ...m,
              streaming: false,
              hasArtifact: opts?.hasArtifact ?? m.hasArtifact,
              filename: opts?.filename ?? m.filename,
            };
            found = true;
            break;
          }
        }
        // 断线补发的 turn_complete 带 assistant_text，本地没有对应消息时补建
        if (!found && opts?.replayedText) {
          messages.push({
            kind: 'assistant',
            id: nextMessageId(),
            text: opts.replayedText,
            streaming: false,
            hasArtifact: opts?.hasArtifact ?? false,
            filename: opts?.filename ?? undefined,
            turnIndex,
            createdAt: Date.now(),
          });
        }
        if (opts?.interrupted) {
          // 中断收尾：把本轮仍 running 的工具卡片标记为 unknown（UI 呈现「?」
          // 灰底）。运行中被中断的工具没有 result 事件，无法判 success/error，
          // 与历史回放 pairToolEvents 的收尾口径一致 —— 绝不留 running。
          for (let i = 0; i < messages.length; i++) {
            const m = messages[i];
            if (
              m.kind === 'tool' &&
              m.turnIndex === turnIndex &&
              m.toolCall.status === 'running'
            ) {
              messages[i] = {
                ...m,
                toolCall: {
                  ...m.toolCall,
                  status: 'unknown' as ToolCall['status'],
                  output: '未返回结果（轮次中断）',
                },
              };
            }
          }
          messages.push({
            kind: 'system',
            id: nextMessageId(),
            level: 'warning',
            text: '轮次已中断',
            turnIndex,
            createdAt: Date.now(),
          });
        }
        return { ...conv, messages, turnActive: false };
      }),
    ),

  // H6：崩溃轮次后端仍会登记产物 —— turn_error 携带 has_artifact 时，
  // 将该轮 assistant 消息标记为携带产物，预览卡片立即出现（无需等历史重拉）。
  // turn_error 不会走 completeTurn，streaming 需一并结束，
  // 否则 extractArtifactTurns 的 !m.streaming 过滤会漏掉本轮。
  markTurnArtifact: (sid, turnIndex) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        const messages = conv.messages.map((m) =>
          m.kind === 'assistant' && m.turnIndex === turnIndex
            ? { ...m, hasArtifact: true, streaming: false }
            : m,
        );
        return { ...conv, messages };
      }),
    ),

  setTurnSaved: (sid, turnIndex, saved) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        const savedTurns = saved
          ? Array.from(new Set([...conv.savedTurns, turnIndex])).sort((a, b) => a - b)
          : conv.savedTurns.filter((t) => t !== turnIndex);
        return { ...conv, savedTurns };
      }),
    ),

  // 工具开始 = 前一段助手文本已完结：无论 delta.final 是否到达，
  // 都把该轮次所有 streaming 消息置为完结。修复「文本输出完光标仍闪
  // 直到工具步骤出现」——此前 streaming 的终止完全依赖 final 帧，若其
  // 延迟/丢失（模型紧接调工具时不发 final），streaming 会一直为 true。
  endTurnStreaming: (sid, turnIndex) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        let changed = false;
        const messages = conv.messages.map((m) => {
          if (m.kind === 'assistant' && m.streaming && m.turnIndex === turnIndex) {
            changed = true;
            return { ...m, streaming: false };
          }
          return m;
        });
        return changed ? { ...conv, messages } : conv;
      }),
    ),

  // 轮次异常收尾（中断 / 崩溃 / 错误）：running 工具无 result 事件收尾，
  // 标记为 unknown（「?」灰底），避免永远显示「执行中」。与历史回放
  // pairToolEvents 对 interrupted 轮的收尾口径一致。
  failRunningTools: (sid, turnIndex) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        let changed = false;
        const messages = conv.messages.map((m) => {
          if (
            m.kind === 'tool' &&
            m.turnIndex === turnIndex &&
            m.toolCall.status === 'running'
          ) {
            changed = true;
            return {
              ...m,
              toolCall: {
                ...m.toolCall,
                status: 'unknown' as ToolCall['status'],
                output: '未返回结果（轮次中断）',
              },
            };
          }
          return m;
        });
        return changed ? { ...conv, messages } : conv;
      }),
    ),

  /**
   * 中止当前轮次（确认弹窗「继续中止」时调用）：结束流式、running 工具收尾为
   * unknown、插入「轮次已中断」系统消息并清除执行中标记。
   * 目的：中止后切回该会话**无需刷新**即可看到中断结果 —— 此前本地没有任何
   * 中断痕迹（只有后端回显/刷新才有），输入栏还会残留执行中状态。
   */
  abortActiveTurn: (sid) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        // 当前轮次索引：取消息中最大的 turnIndex。不能只看 assistant 消息 ——
        // 本轮若「工具先行、尚无助手文本」（appendAssistantText 对空白文本不建
        // 消息）则本轮没有 assistant 消息，按它推导会落到上一轮的索引，本轮
        // running 的工具卡片匹配不上、永久停留在「执行中」。
        let turnIndex = -1;
        for (const m of conv.messages) {
          if (m.kind !== 'assistant' && m.kind !== 'tool') continue;
          if (m.turnIndex > turnIndex) turnIndex = m.turnIndex;
        }
        let messages = conv.messages.map((m) => {
          if (m.kind === 'assistant' && m.streaming) return { ...m, streaming: false };
          if (
            m.kind === 'tool' &&
            m.turnIndex === turnIndex &&
            m.toolCall.status === 'running'
          ) {
            return {
              ...m,
              toolCall: {
                ...m.toolCall,
                status: 'unknown' as ToolCall['status'],
                output: '未返回结果（轮次中断）',
              },
            };
          }
          return m;
        });
        // 去重：末尾若已有「轮次已中断」提示则不再插入（避免重复中止堆叠）
        const already = messages
          .slice(-3)
          .some((m) => m.kind === 'system' && m.text === '轮次已中断');
        if (!already) {
          messages = [
            ...messages,
            {
              kind: 'system',
              id: nextMessageId(),
              level: 'warning',
              text: '轮次已中断',
              turnIndex,
              createdAt: Date.now(),
            },
          ];
        }
        return { ...conv, messages, turnActive: false };
      }),
    ),

  addToolStart: (sid, turnIndex, toolName, input) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        const toolCall: ToolCall = {
          id: nextMessageId(),
          toolName,
          input,
          output: null,
          status: 'running',
          turnIndex,
          startedAt: Date.now(),
        };
        return {
          ...conv,
          messages: [
            ...conv.messages,
            { kind: 'tool', id: toolCall.id, toolCall, turnIndex, createdAt: Date.now() },
          ],
        };
      }),
    ),

  addToolEnd: (sid, turnIndex, toolName, output, isError) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        const messages = [...conv.messages];
        // 匹配同轮次同名的 running 工具卡片
        for (let i = messages.length - 1; i >= 0; i--) {
          const m = messages[i];
          if (
            m.kind === 'tool' &&
            m.turnIndex === turnIndex &&
            m.toolCall.status === 'running' &&
            m.toolCall.toolName === toolName
          ) {
            messages[i] = {
              ...m,
              toolCall: { ...m.toolCall, output, status: isError ? 'error' : 'success' },
            };
            return { ...conv, messages };
          }
        }
        return conv;
      }),
    ),

  setTodo: (sid, markdown) =>
    set((state) => withConversation(state, sid, (conv) => ({ ...conv, todoMarkdown: markdown }))),

  // 权限/编辑审批卡片：进消息流而非模态框（与权限策略无关的展示层，
  // full_auto 模式下后端不发 approval_request，天然豁免）。
  addApproval: (sid, frame) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        const rid = frame.request_id;
        // 同 request_id 已存在（重连补发）则忽略，避免重复卡片
        if (
          rid &&
          conv.messages.some((m) => m.kind === 'approval' && m.requestId === rid)
        ) {
          return conv;
        }
        const modal = frame.modal;
        return {
          ...conv,
          messages: [
            ...conv.messages,
            {
              kind: 'approval',
              id: nextMessageId(),
              requestId: rid ?? '',
              // modal 为空时按 permission 保守处理
              modalKind: modal?.kind ?? 'permission',
              toolName: modal?.tool_name,
              reason: modal?.reason,
              path: modal?.path,
              diff: modal?.diff,
              added: modal?.added,
              removed: modal?.removed,
              status: 'pending',
              turnIndex: frame.turn_index,
              createdAt: Date.now(),
              // 首次收到时刻：倒计时基准（重连补发保留，不重置）
              receivedAt: Date.now(),
            },
          ],
        };
      }),
    ),

  markApprovalResolved: (sid, requestId, status, decision) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        const messages = conv.messages.map((m) =>
          m.kind === 'approval' && m.requestId === requestId && m.status === 'pending'
            ? { ...m, status, decision }
            : m,
        );
        return { ...conv, messages };
      }),
    ),

  markApprovalsTimeout: (sid) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        const messages = conv.messages.map((m) =>
          m.kind === 'approval' && m.status === 'pending'
            ? { ...m, status: 'timeout' as const }
            : m,
        );
        return { ...conv, messages };
      }),
    ),

  // 智能体提问卡片：进消息流而非模态框（question 类与权限策略无关，
  // 也不受 capabilities.approvals 开关影响）。
  addQuestion: (sid, frame) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        const rid = frame.request_id;
        // 同 request_id 已存在（重连补发）则忽略，避免重复卡片
        if (
          rid &&
          conv.messages.some((m) => m.kind === 'question' && m.requestId === rid)
        ) {
          return conv;
        }
        return {
          ...conv,
          messages: [
            ...conv.messages,
            {
              kind: 'question',
              id: nextMessageId(),
              requestId: rid ?? '',
              question: frame.modal?.question ?? '',
              status: 'pending',
              turnIndex: frame.turn_index,
              createdAt: Date.now(),
            },
          ],
        };
      }),
    ),

  markQuestionAnswered: (sid, requestId, answer) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        const messages = conv.messages.map((m) =>
          m.kind === 'question' && m.requestId === requestId && m.status === 'pending'
            ? { ...m, status: 'answered' as const, answer }
            : m,
        );
        return { ...conv, messages };
      }),
    ),

  markQuestionsTimeout: (sid) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        const messages = conv.messages.map((m) =>
          m.kind === 'question' && m.status === 'pending'
            ? { ...m, status: 'timeout' as const }
            : m,
        );
        return { ...conv, messages };
      }),
    ),

  addSystemMessage: (sid, level, text) =>
    set((state) =>
      withConversation(state, sid, (conv) => ({
        ...conv,
        messages: [
          ...conv.messages,
          { kind: 'system', id: nextMessageId(), level, text, turnIndex: -1, createdAt: Date.now() },
        ],
      })),
    ),

  setTurnActive: (sid, active) =>
    set((state) => withConversation(state, sid, (conv) => ({ ...conv, turnActive: active }))),

  markLastTurnFailed: (sid) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        for (let i = conv.messages.length - 1; i >= 0; i--) {
          const m = conv.messages[i];
          if (m.kind === 'user') {
            return { ...conv, lastFailed: { msgId: m.id, prompt: m.text }, turnActive: false };
          }
        }
        return { ...conv, turnActive: false };
      }),
    ),

  clearLastTurnFailed: (sid) =>
    set((state) =>
      withConversation(state, sid, (conv) =>
        conv.lastFailed === null ? conv : { ...conv, lastFailed: null },
      ),
    ),

  requestEditRetry: (sid) =>
    set((state) =>
      withConversation(state, sid, (conv) =>
        conv.lastFailed === null
          ? conv
          : {
              ...conv,
              editRetry: {
                text: conv.lastFailed.prompt,
                nonce: (conv.editRetry?.nonce ?? 0) + 1,
              },
            },
      ),
    ),

  hydrateHistory: (sid, turns) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        const messages: Message[] = [];
        const savedTurns: number[] = [];
        for (const turn of turns) {
          const startedAt = Date.parse(turn.started_at) || Date.now();
          const finishedAt = turn.finished_at ? Date.parse(turn.finished_at) : startedAt;
          if (turn.saved_at) savedTurns.push(turn.turn_index);
          messages.push({
            kind: 'user',
            id: nextMessageId(),
            text: turn.prompt,
            turnIndex: turn.turn_index,
            createdAt: startedAt,
          });
          // 工具过程：call/result 事件配对成工具卡片，插在问答气泡之间
          // （过程发生在助手最终回复之前），由 MessageList 聚合进折叠区。
          for (const toolCall of pairToolEvents(
            turn.tool_events ?? [],
            turn.turn_index,
            startedAt,
          )) {
            messages.push({
              kind: 'tool',
              id: toolCall.id,
              toolCall,
              turnIndex: turn.turn_index,
              createdAt: startedAt,
            });
          }
          // 空白助手文本（含历史数据里只有空格/换行的）不建消息，
          // 与实时路径（replaceAssistantText / toRows）口径一致
          if (turn.assistant_text && !isBlankText(turn.assistant_text)) {
            messages.push({
              kind: 'assistant',
              id: nextMessageId(),
              text: turn.assistant_text,
              streaming: false,
              hasArtifact: turn.has_artifact ?? false,
              filename: turn.filename ?? undefined,
              turnIndex: turn.turn_index,
              createdAt: finishedAt,
            });
          }
          if (turn.status === 'interrupted') {
            messages.push({
              kind: 'system',
              id: nextMessageId(),
              level: 'warning',
              text: '轮次已中断',
              turnIndex: turn.turn_index,
              createdAt: finishedAt,
            });
          }
          if (turn.error_message) {
            messages.push({
              kind: 'system',
              id: nextMessageId(),
              level: 'error',
              text: turn.error_message,
              turnIndex: turn.turn_index,
              createdAt: finishedAt,
            });
          }
        }
        // 整体替换（F2.1 保证此时本地为空），不做插入合并
        // 最后一轮失败（failed/timed_out）→ 标记待重试（「编辑」按钮定位到该用户消息）
        const lastTurn = turns[turns.length - 1];
        let lastFailed: { msgId: string; prompt: string } | null = null;
        if (lastTurn && (lastTurn.status === 'failed' || lastTurn.status === 'timed_out')) {
          const userMsg = messages.find(
            (m) => m.kind === 'user' && m.turnIndex === lastTurn.turn_index,
          );
          if (userMsg && userMsg.kind === 'user') {
            lastFailed = { msgId: userMsg.id, prompt: userMsg.text };
          }
        }
        // 历史均为终态轮次：重置 turnActive，避免切走时中断的任务残留
        // 执行中状态（无终态帧可达），切回后输入栏永久禁用。
        return { ...conv, messages, savedTurns, hydratedAt: Date.now(), lastFailed, turnActive: false };
      }),
    ),

  pushInputHistory: (sid, text) =>
    set((state) =>
      withConversation(state, sid, (conv) => ({
        ...conv,
        inputHistory:
          conv.inputHistory[conv.inputHistory.length - 1] === text
            ? conv.inputHistory
            : [...conv.inputHistory, text].slice(-100),
      })),
    ),

  clearMessages: (sid) =>
    set((state) =>
      withConversation(state, sid, (conv) => ({ ...conv, messages: [], todoMarkdown: '' })),
    ),

  addUploadedDoc: (sid, doc) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        const rest = conv.uploadedDocs.filter((d) => d.path !== doc.path);
        return { ...conv, uploadedDocs: [...rest, doc] };
      }),
    ),

  removeUploadedDoc: (sid, path) =>
    set((state) =>
      withConversation(state, sid, (conv) => ({
        ...conv,
        uploadedDocs: conv.uploadedDocs.filter((d) => d.path !== path),
      })),
    ),

  markTurnFiles: (sid, paths) =>
    set((state) =>
      withConversation(state, sid, (conv) => ({ ...conv, pendingTurnFiles: [...new Set(paths)] })),
    ),

  clearConsumedDocs: (sid) =>
    set((state) =>
      withConversation(state, sid, (conv) => {
        // 未消费过文档（含历史重放的 turn_complete）：原样返回，避免无谓重渲染
        if (conv.pendingTurnFiles.length === 0) return conv;
        const consumed = new Set(conv.pendingTurnFiles);
        return {
          ...conv,
          uploadedDocs: conv.uploadedDocs.filter((d) => !consumed.has(d.path)),
          pendingTurnFiles: [],
        };
      }),
    ),

  clearPendingTurnFiles: (sid) =>
    set((state) =>
      withConversation(state, sid, (conv) =>
        conv.pendingTurnFiles.length === 0 ? conv : { ...conv, pendingTurnFiles: [] },
      ),
    ),

  removeConversation: (sid) =>
    set((state) => {
      const conversations = { ...state.conversations };
      delete conversations[sid];
      return { conversations };
    }),
}));

export function getConversation(
  conversations: Record<string, ConversationState>,
  sid: string | null,
): ConversationState {
  return (sid && conversations[sid]) || emptyConversation();
}
