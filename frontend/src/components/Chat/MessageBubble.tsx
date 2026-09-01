// 消息气泡（对话页重设计 2026-08）：
// - 用户：右侧紧凑气泡，失败轮悬停出现「编辑」按钮（原文回填输入栏，改后重提）
// - 助手：无气泡、通栏排版，头像 + 名称引导阅读
// - 系统：居中轻提示；工具：状态条（ToolCallCard）

import { memo, useState } from 'react';
import { AlertTriangle, Check, Copy, Info, Pencil, XCircle } from 'lucide-react';
import { useLocation } from 'react-router-dom';
import { getAgentByRoute } from '../../platform/registry';
import { useConversationStore } from '../../store/conversationStore';
import type { Message } from '../../types/conversation';
import type { ApprovalReply } from '../../types/ws';
import { ArtifactCard } from '../Artifact/ArtifactCard';
import { AssistantStream } from './AssistantStream';
import { HIDDEN_TOOLS, ToolCallCard } from './ToolCallCard';
import { QuestionCard } from './QuestionCard';
import { ApprovalCard } from './ApprovalCard';

/** HH:mm 时钟时间（消息头时间戳）。 */
function clockTime(ts: number): string {
  const d = new Date(ts);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

/** 复制到剪贴板，失败静默（非安全上下文不可用）。 */
async function copyText(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    // ignore
  }
}

const SYSTEM_META = {
  info: { Icon: Info, className: 'text-accent' },
  warning: { Icon: AlertTriangle, className: 'text-warn' },
  error: { Icon: XCircle, className: 'text-err' },
} as const;

export const MessageBubble = memo(function MessageBubble({
  message,
  sid,
  onOpenArtifact,
  onApprove,
}: {
  message: Message;
  sid: string;
  /** 点击产物卡片展开右栏详情预览。 */
  onOpenArtifact?: (turnIndex: number) => void;
  /** 智能体提问卡片提交回答（与模态框 approve 同签名）。 */
  onApprove: (requestId: string, allowed: boolean, reply?: ApprovalReply, answer?: string) => boolean;
}) {
  // 消息内嵌产物按能力域媒体类型渲染（video / image / html）
  const mediaType = getAgentByRoute(useLocation().pathname)?.artifactMediaTypes[0] ?? 'video/mp4';
  // 失败轮的用户消息（编辑按钮定位）
  const failedMsgId = useConversationStore(
    (s) => s.conversations[sid]?.lastFailed?.msgId ?? null,
  );
  /** 复制成功态（1.5s 后复位，仅作轻量反馈）。 */
  const [copied, setCopied] = useState(false);

  if (message.kind === 'tool') {
    // 只读类内部操作（read_file/grep/glob 等）不进入对话流：
    // 内部路径与探索过程属实现细节，对用户只有噪音。
    if (HIDDEN_TOOLS.has(message.toolCall.toolName)) {
      return null;
    }
    return (
      <div className="chat-col">
        <ToolCallCard toolCall={message.toolCall} />
      </div>
    );
  }

  if (message.kind === 'question') {
    return (
      <QuestionCard
        message={message}
        onSubmit={(requestId, answer) => onApprove(requestId, true, undefined, answer)}
      />
    );
  }

  if (message.kind === 'approval') {
    return (
      <div className="chat-col">
        <ApprovalCard
          sid={sid}
          message={message}
          onApprove={(requestId, allowed, reply) =>
            onApprove(requestId, allowed, reply, undefined)
          }
        />
      </div>
    );
  }

  if (message.kind === 'system') {
    const { Icon, className } = SYSTEM_META[message.level];
    return (
      <div className="chat-col">
        <div className={`msg-system ${className}`}>
          <Icon size={12} />
          <span>{message.text}</span>
        </div>
      </div>
    );
  }

  if (message.kind === 'user') {
    const failed = failedMsgId === message.id;
    return (
      <div className="chat-col msg-user-row">
        <div className="msg-user-wrap">
          {failed && (
            <button
              type="button"
              className="msg-edit-btn"
              title="编辑后重新提交"
              aria-label="编辑后重新提交"
              data-testid="msg-edit-btn"
              onClick={() => useConversationStore.getState().requestEditRetry(sid)}
            >
              <Pencil size={12} />
              编辑
            </button>
          )}
          <div className="msg-user-bubble">
            <p>{message.text}</p>
          </div>
        </div>
      </div>
    );
  }

  // assistant：无气泡通栏排版；已完结的空消息（无正文）不渲染——
  // 避免历史数据/异常帧产生的空消息渲染出孤立头像（兜底，正常路径
  // 已由 store 层过滤空增量）。
  if (!message.text && !message.streaming) {
    return null;
  }
  return (
    <div className="chat-col">
      <div className="msg-agent-head">
        <span className="msg-agent-avatar" aria-hidden>
          设
        </span>
        <span className="msg-agent-name">设计智能体</span>
        <time
          className="msg-agent-time"
          dateTime={new Date(message.createdAt).toISOString()}
        >
          {clockTime(message.createdAt)}
        </time>
        <button
          type="button"
          className="msg-agent-copy"
          aria-label="复制助手回复"
          title="复制"
          onClick={() => {
            void copyText(message.text).then(() => {
              setCopied(true);
              window.setTimeout(() => setCopied(false), 1500);
            });
          }}
        >
          {copied ? <Check size={12} /> : <Copy size={12} />}
        </button>
      </div>
      <div className="msg-agent-body">
        <AssistantStream text={message.text} streaming={message.streaming} />
        {message.hasArtifact && message.turnIndex >= 0 && (
          <ArtifactCard
            sid={sid}
            turnIndex={message.turnIndex}
            mediaType={mediaType}
            onOpen={onOpenArtifact}
          />
        )}
      </div>
    </div>
  );
});
