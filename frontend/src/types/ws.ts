// WebSocket 帧类型 — 与 session-service `app/routers/ws.py` +
// `app/session/supervisor.py::_map_event` 的实际协议对齐。

// ---- 客户端 → 服务端 ----

export type ApprovalReply = 'once' | 'always' | 'reject';

export interface SubmitFrame {
  type: 'submit';
  text: string;
  /** 静默切换执行策略：随本轮提交下发（与当前策略不同时后端内部切换）。 */
  permission_mode?: string;
  /** 已上传的需求说明文档路径列表（相对会话工作区，如「requirement-docs/需求说明.pdf」）。
   *  后端会把 read-document 解析出的 markdown 内容（或解析提示）注入到 text 前。 */
  files?: string[];
}

export interface InterruptFrame {
  type: 'interrupt';
}

export interface ApprovalFrame {
  type: 'approve';
  request_id: string;
  allowed: boolean;
  reply?: ApprovalReply;
  answer?: string;
}

export interface PingFrame {
  type: 'ping';
}

export type ClientFrame = SubmitFrame | InterruptFrame | ApprovalFrame | PingFrame;

// ---- 服务端 → 客户端 ----

export interface SessionReadyFrame {
  type: 'session_ready';
  session_id?: string;
  /** 会话已就绪但仍有轮次在执行（重连场景）：前端据此保持 turnActive。 */
  turn_active?: boolean;
}

export interface DeltaFrame {
  type: 'delta';
  text: string;
  turn_index: number;
  /** final 帧语义：权威全文覆写（replace），非追加。 */
  final?: boolean;
}

export interface TurnCompleteFrame {
  type: 'turn_complete';
  turn_index: number;
  interrupted?: boolean;
  replayed?: boolean;
  assistant_text?: string | null;
  /** 该轮次是否注册了产物；旧后端可能缺失，缺失按 false 处理。 */
  has_artifact?: boolean;
  /** 产物真实文件名（如 index.html），仅用于展示；定位仍按会话 + 轮次。 */
  filename?: string | null;
}

export interface ToolStartFrame {
  type: 'tool_start';
  tool_name: string | null;
  tool_input: Record<string, unknown> | null;
  turn_index: number;
}

export interface ToolEndFrame {
  type: 'tool_end';
  tool_name: string | null;
  output: string | null;
  is_error: boolean | null;
  turn_index: number;
}

export interface TodoFrame {
  type: 'todo';
  todo_markdown: string | null;
  turn_index: number;
}

/** modal 载荷：kind=permission/edit_diff/question（来自 openharness backend_host）。 */
export interface ApprovalModal {
  kind: 'permission' | 'edit_diff' | 'question' | string;
  request_id?: string;
  tool_name?: string;
  reason?: string;
  path?: string;
  diff?: string;
  added?: number;
  removed?: number;
  question?: string;
  [key: string]: unknown;
}

export interface ApprovalRequestFrame {
  type: 'approval_request';
  request_id: string | null;
  modal: ApprovalModal | null;
  turn_index: number;
}

/**
 * 全自动模式下的提问自动作答回执：等待用户超过阈值后，后端以
 * question_auto_answer_text 代替用户作答并让轮次继续（非失败帧）。
 */
export interface QuestionAutoAnsweredFrame {
  type: 'question_auto_answered';
  request_id: string | null;
  answer: string;
  turn_index: number;
}

export interface BusyFrame {
  type: 'busy';
}

export interface PongFrame {
  type: 'pong';
}

export interface ErrorFrame {
  type: 'error';
  message: string;
  /** 准入失败时携带的 reason 常量（TENANT_QUOTA_EXCEEDED/CAPACITY_FULL/SESSION_UNAVAILABLE），随后 close。 */
  code?: string;
}

export interface TurnErrorFrame {
  type: 'turn_error';
  message: string;
  turn_index?: number;
  /** 崩溃发生在文件已写入之后时，后端仍登记产物并在本帧携带该标记；缺失按 false。 */
  has_artifact?: boolean;
  /** 结构化错误码；首个取值 "approval_timeout"，缺失时按文案匹配回退。 */
  code?: string;
}

/** 无操作驱逐通知（随后后端以 4001 关闭连接）：前端冻结自动重连，提交时唤醒。 */
export interface SessionEvictedFrame {
  type: 'session_evicted';
  reason?: string;
}

/** 未知后端事件的透明透传帧。 */
export interface GenericEventFrame {
  type: 'event';
  event: Record<string, unknown>;
  turn_index?: number;
}

/** 后端命令回执帧（/model 用法错误、未知模型等）：消息流展示。 */
export interface SystemFrame {
  type: 'system';
  message: string;
}

/**
 * 中断上下文接回帧：上一轮因中断/超时/模型错误未正常收尾，后端在本次提交前
 * 已向 agent 注入「续接叙述」。不进对话流（内部指令），只在消息流留一条提示。
 */
export interface ContextRecoveredFrame {
  type: 'context_recovered';
  message: string;
}

/**
 * 本轮自动重试帧（非失败）：模型返回空回复等「没吐字」类错误后，后端已下发
 * 催答、轮次继续由 agent 重答。前端保持 turnActive（不显示「失败」），
 * 仅给一条进行中的轻提示（文案已带「第 N/上限 次」计数）。
 */
export interface TurnRetryingFrame {
  type: 'turn_retrying';
  /** 重试原因：empty_reply（模型空回复）/ model_error（同类模型侧兜底异常）。 */
  reason?: string;
  /** 第几次重试（从 1 起）。 */
  attempt?: number;
  message: string;
  turn_index?: number;
}

/**
 * 模型切换成功确认帧（静默）：切换对用户无感，不进消息流，
 * 前端仅据此校正下拉显示态（下拉已乐观更新，此处兜底对齐后端实际值）。
 */
export interface ModelSwitchedFrame {
  type: 'model_switched';
  model: string;
}

export type ServerFrame =
  | SessionReadyFrame
  | DeltaFrame
  | TurnCompleteFrame
  | ToolStartFrame
  | ToolEndFrame
  | TodoFrame
  | ApprovalRequestFrame
  | QuestionAutoAnsweredFrame
  | BusyFrame
  | PongFrame
  | ErrorFrame
  | TurnErrorFrame
  | SessionEvictedFrame
  | GenericEventFrame
  | SystemFrame
  | ContextRecoveredFrame
  | TurnRetryingFrame
  | ModelSwitchedFrame;

/** WS 连接状态机。 */
export type WsStatus =
  | 'idle'
  | 'connecting'
  | 'ready'
  | 'reconnecting'
  | 'auth_failed'
  | 'session_closed'
  | 'session_not_found'
  | 'rate_limited'
  /** 4430 租户并发配额已满：不自动重连，等待手动重试。 */
  | 'quota_exceeded'
  /** 4001 无操作驱逐：不自动重连（冻结），发送消息时唤醒（提交触发重连）。 */
  | 'evicted'
  | 'failed'
  | 'closed';
