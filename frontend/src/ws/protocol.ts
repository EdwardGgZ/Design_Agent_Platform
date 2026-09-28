// WebSocket 客户端-服务器协议定义。
//
// oh --backend-only 双向协议桥接到 WebSocket：
// - 客户端帧：{ type: "submit"|"approve"|"retry"|... }
// - 服务器帧：{ type: "assistant_delta"|"tool_started"|... }

// ── 服务器 → 客户端帧 ──

export interface BaseServerFrame {
  type: string;
  [key: string]: unknown;
}

/** assistant_delta —— LLM 逐 token 增量文本。 */
export interface AssistantDeltaFrame extends BaseServerFrame {
  type: 'assistant_delta';
  text: string;
  turn_index: number;
}

/** tool_started —— 工具调用开始。 */
export interface ToolStartedFrame extends BaseServerFrame {
  type: 'tool_started';
  tool_name: string;
  tool_use_id: string;
  turn_index: number;
}

/** tool_result —— 工具返回结果。 */
export interface ToolResultFrame extends BaseServerFrame {
  type: 'tool_result';
  tool_name: string;
  tool_use_id: string;
  content: unknown;
  turn_index: number;
}

/** line_complete —— 一行完整输出（不拆分增量）。 */
export interface LineCompleteFrame extends BaseServerFrame {
  type: 'line_complete';
  line: string;
  turn_index: number;
}

/** turn_complete —— 本轮对话结束。 */
export interface TurnCompleteFrame extends BaseServerFrame {
  type: 'turn_complete';
  turn_index: number;
  artifacts?: ArtifactEntry[];
}

/** turn_error —— 本轮出错。 */
export interface TurnErrorFrame extends BaseServerFrame {
  type: 'turn_error';
  turn_index: number;
  message: string;
  code?: string;
}

/** approval_request —— 请求用户批准操作。 */
export interface ApprovalRequestFrame extends BaseServerFrame {
  type: 'approval_request';
  request_id: string;
  tool_name: string;
  action: string;
}

/** heartbeat —— 心跳。 */
export interface HeartbeatFrame extends BaseServerFrame {
  type: 'heartbeat';
  server_time: number;
}

/** backend_start_failed —— 子进程启动失败。 */
export interface BackendStartFailedFrame extends BaseServerFrame {
  type: 'backend_start_failed';
  message: string;
}

/** state_snapshot —— oh 状态快照（resume 恢复）。 */
export interface StateSnapshotFrame extends BaseServerFrame {
  type: 'state_snapshot';
  oh_session_id: string;
  turn_count: number;
}

/** context_recovered —— 恢复会话时后端注入了「中断轮次保存点」上下文。
 *  对用户不可见（不进入对话流），仅用于前端展示一条「已接续上轮任务」提示。 */
export interface ContextRecoveredFrame extends BaseServerFrame {
  type: 'context_recovered';
  message: string;
}

/** turn_retrying —— 模型空回复等可重试错误，后端自动催答重试中。
 *  轮次尚未终态，前端展示一条「正在自动重试」提示，不当作失败。 */
export interface TurnRetryingFrame extends BaseServerFrame {
  type: 'turn_retrying';
  reason?: string;
  attempt?: number;
  message: string;
  turn_index?: number;
}

export type ServerFrame =
  | AssistantDeltaFrame
  | ToolStartedFrame
  | ToolResultFrame
  | LineCompleteFrame
  | TurnCompleteFrame
  | TurnErrorFrame
  | ApprovalRequestFrame
  | HeartbeatFrame
  | BackendStartFailedFrame
  | StateSnapshotFrame
  | ContextRecoveredFrame
  | TurnRetryingFrame
  | BaseServerFrame; // 未知类型原样转发

// ── 产物 ──

export interface ArtifactEntry {
  name: string;
  path: string;
  mime_type: string;
  size_bytes: number;
}

// ── 客户端 → 服务器帧 ──

export interface SubmitFrame {
  type: 'submit';
  text: string;
  turn_index?: number;
  /** 静默切换执行策略：随本轮提交下发（与当前策略不同时后端内部切换）。 */
  permission_mode?: string;
}

export interface ApproveFrame {
  type: 'approve';
  request_id: string;
  allowed: boolean;
}

export interface RetryFrame {
  type: 'retry';
}

export interface PingFrame {
  type: 'ping';
}

export type ClientFrame = SubmitFrame | ApproveFrame | RetryFrame | PingFrame;

// ── WS URL 构建 ──

import { API_BASE_PATH } from '../utils/constants';

/** 构建 WS URL：/design_agent/v1/sessions/{sid}/ws?last_turn_index=N&user_login=...&resume=true */
export function buildWsUrl(
  sid: string,
  lastTurnIndex: number | null,
  loginName?: string | null,
  base?: string,
  resume?: boolean,
): string {
  const origin = base ?? window.location.origin.replace(/^http/, 'ws');
  const url = new URL(`${API_BASE_PATH}/v1/sessions/${sid}/ws`, origin);
  if (lastTurnIndex !== null && lastTurnIndex >= 0) {
    url.searchParams.set('last_turn_index', String(lastTurnIndex));
  }
  // GUIP 用户身份（WS 头无法在浏览器 WS API 自定义，走 query param）
  if (loginName) url.searchParams.set('user_login', loginName);
  // COLD 会话恢复：resume=true 时后端尝试从快照重建容器并恢复数据（rehydrate），
  // 避免 resume=false 被后端以 SESSION_COLD 拒绝（「会话未活跃，请先调用 /activate」）。
  if (resume) url.searchParams.set('resume', 'true');
  return url.toString();
}
