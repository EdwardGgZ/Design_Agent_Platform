// 对话领域类型（消息、工具调用、轮次、产物）。

export type MessageRole = 'user' | 'assistant' | 'system';

/**
 * unknown：已发起但因轮次中断/异常终止而**没有结果返回**（仅历史回显出现）。
 * 不能沿用 running —— 那会让历史消息永远显示执行中的转圈动画。
 */
export type ToolCallStatus = 'running' | 'success' | 'error' | 'unknown';

export interface ToolCall {
  id: string;
  toolName: string;
  input: Record<string, unknown> | null;
  output: string | null;
  status: ToolCallStatus;
  turnIndex: number;
  startedAt: number;
}

export type TurnStatus =
  | 'running'
  | 'completed'
  | 'failed'
  | 'interrupted'
  | 'timed_out';

interface MessageBase {
  id: string;
  turnIndex: number;
  createdAt: number;
}

export interface UserMessage extends MessageBase {
  kind: 'user';
  text: string;
}

export interface AssistantMessage extends MessageBase {
  kind: 'assistant';
  text: string;
  /** 流式接收中（打字光标）。 */
  streaming: boolean;
  /** 轮次完成且有产物时填充，用于内嵌视频预览。 */
  hasArtifact: boolean;
  /** 产物真实文件名（仅展示用；定位仍按会话 + 轮次）。 */
  filename?: string;
}

export interface SystemMessage extends MessageBase {
  kind: 'system';
  level: 'info' | 'warning' | 'error';
  text: string;
}

export interface ToolMessage extends MessageBase {
  kind: 'tool';
  toolCall: ToolCall;
}

/** 智能体提问（ask_user_question）：以卡片形式嵌入消息流，替代模态框。 */
export type QuestionStatus = 'pending' | 'answered' | 'timeout';

export interface QuestionMessage extends MessageBase {
  kind: 'question';
  /** 审批请求 id（后端 modal.request_id），提交答案时回传。 */
  requestId: string;
  question: string;
  status: QuestionStatus;
  /** 用户提交的回答（status=answered 时回显）。 */
  answer?: string;
}

/** 权限/编辑审批（approval_request）：以卡片形式嵌入消息流，替代模态框。 */
export type ApprovalStatus = 'pending' | 'approved' | 'rejected' | 'timeout';

/** 审批决策：允许一次 / 始终允许 / 拒绝（与后端 ApprovalReply 一致）。 */
export type ApprovalDecision = 'once' | 'always' | 'reject';

export interface ApprovalMessage extends MessageBase {
  kind: 'approval';
  /** 后端 modal.request_id，决策时回传。 */
  requestId: string;
  /** modal.kind：permission / edit_diff；未知类型按 permission 保守处理。 */
  modalKind: string;
  toolName?: string;
  reason?: string;
  path?: string;
  diff?: string;
  added?: number;
  removed?: number;
  status: ApprovalStatus;
  /** 用户最终决策（once/always/reject），用于结果回显。 */
  decision?: ApprovalDecision;
  /** 首次收到时刻：超时倒计时基准（重连补发不重置）。 */
  receivedAt: number;
}

export type Message =
  | UserMessage
  | AssistantMessage
  | SystemMessage
  | ToolMessage
  | QuestionMessage
  | ApprovalMessage;
