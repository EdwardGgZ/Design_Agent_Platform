// 消息气泡（对话页重设计 2026-08）：
// - 用户：右侧紧凑气泡 + 头像，失败轮出现「编辑」按钮（原文回填输入栏，改后重提）
// - 助手：左侧头像 + 名称，正文同样包进气泡（与用户消息对称）
// - 系统：居中轻提示；工具调用由 MessageList 聚合为可折叠的「执行过程」组

import { memo } from 'react';
import { AlertTriangle, Info, Pencil, XCircle } from 'lucide-react';
import { useLocation } from 'react-router-dom';
import { getAgentByRoute } from '../../platform/registry';
import { useAuthStore } from '../../store/authStore';
import { useConversationStore } from '../../store/conversationStore';
import type { Message } from '../../types/conversation';
import type { ApprovalReply } from '../../types/ws';
import { ArtifactCard } from '../Artifact/ArtifactCard';
import { AssistantStream } from './AssistantStream';
import { Avatar } from './Avatar';
import { QuestionCard } from './QuestionCard';
import { ApprovalCard } from './ApprovalCard';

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
  /** 智能体头像（能力域可配置；未配置时 Avatar 回退为文字徽标「设计」）。 */
  const agentAvatar = getAgentByRoute(useLocation().pathname)?.avatar || undefined;
  /** 用户头像（GUIP 下发；未下发时回退为文字徽标「用户」）。 */
  const userAvatar = useAuthStore((s) => s.guipUser?.avatarUrl || undefined);
  // 失败轮的用户消息（编辑按钮定位）
  const failedMsgId = useConversationStore(
    (s) => s.conversations[sid]?.lastFailed?.msgId ?? null,
  );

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
          <Avatar variant="user" fallback="用户" src={userAvatar} />
        </div>
      </div>
    );
  }

  // assistant：左侧头像 + 气泡排版；已完结的空消息（无正文）不渲染——
  // 避免历史数据/异常帧产生的空消息渲染出孤立头像（兜底，正常路径
  // 已由 store 层过滤空增量）。
  if (message.kind !== 'assistant') return null;
  if (!message.text && !message.streaming) {
    return null;
  }
  return (
    <div className="chat-col msg-agent-row">
      <Avatar variant="agent" fallback="设计" src={agentAvatar} />
      <div className="msg-agent-wrap">
        <span className="msg-agent-name">设计智能体</span>
        <div className="msg-agent-bubble">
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
    </div>
  );
});
