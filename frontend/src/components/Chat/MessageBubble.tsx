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
import { AssistantBody, ThinkBlock, useThinkSegments } from './AssistantStream';
import { Avatar } from './Avatar';
import { QuestionCard } from './QuestionCard';
import { ApprovalCard } from './ApprovalCard';
import { formatMessageTime } from '../../utils/format';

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
  /** 用户头像（GUIP 下发；未下发时回退为文字徽标「用户」）。
      智能体头像/名字由 MessageList 的轮次组头行（TurnHeaderRow）统一承载。 */
  const userAvatar = useAuthStore((s) => s.guipUser?.avatarUrl || undefined);
  // 失败轮的用户消息（编辑按钮定位）
  const failedMsgId = useConversationStore(
    (s) => s.conversations[sid]?.lastFailed?.msgId ?? null,
  );
  // 思考段 / 正文段切分（hooks 必须无条件调用，故放在所有 early return 之前；
  // 非助手消息传空串，切分开销为零）
  const { segments, thinks, bodies } = useThinkSegments(
    message.kind === 'assistant' ? message.text : '',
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
        {/* relative：作为用户头像（右外侧悬停）的定位锚点 */}
        <div className="msg-user-wrap relative">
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
          {/* 头像与气泡的间距由 .msg-user-wrap 的 gap 控制（纯 flex 排列）。
              不能加 absolute/right 偏移 —— position 被非 @layer 的 demo.css
              锁定为 relative，right 偏移仍生效会造成头像错位（曾为此调整
              多次无效，根因即此处）。 */}
          <Avatar variant="user" src={userAvatar} />
        </div>
        {/* 消息时间：气泡外右下角（与助手消息时间对称） */}
        <div className="msg-time">{formatMessageTime(message.createdAt)}</div>
      </div>
    );
  }

  // assistant 正文：头像与「设计智能体」名字已由 MessageList 的轮次组头行
  // 承载（每个用户回合只在开头出现一次），此处仅渲染正文气泡，不再重复。
  // 空消息但带产物（如部分视频轮次只有产物无正文）仍需渲染气泡容纳产物；
  // 两者皆空则不渲染（兜底，避免孤立气泡，正常路径已由 store 层过滤）。
  if (message.kind !== 'assistant') return null;
  const hasArtifact = message.hasArtifact && message.turnIndex >= 0;
  // 判空按「切掉 <think> 段后是否还有可见内容」而非 text 非空：单独的
  // `</think>`（无思考内容也无正文）切完为空，按 text 非空渲染就成了空气泡。
  const hasContent = segments.length > 0;
  if (!hasContent && !message.streaming && !hasArtifact) {
    return null;
  }
  return (
    <div className="chat-col">
      {/* 思考过程：气泡之外的独立灰色折叠框 —— 不进气泡，避免与正文同框、
          也不产生「只有思考」的空气泡 */}
      {thinks.length > 0 && (
        <div className="msg-think-group">
          {thinks.map((seg, i) => (
            <ThinkBlock key={i} text={seg.text} />
          ))}
        </div>
      )}
      {(bodies.length > 0 || hasArtifact) && (
        <div className="msg-agent-wrap">
          <div className="msg-agent-bubble">
            {bodies.length > 0 && (
              <AssistantBody segments={bodies} streaming={message.streaming} />
            )}
            {/* 产物内嵌于正文气泡内（embedded）：分隔线下方展示文件卡，
                随气泡同框，视觉上是正文内容的一部分 */}
            {hasArtifact && (
              <ArtifactCard
                sid={sid}
                turnIndex={message.turnIndex}
                mediaType={mediaType}
                filename={message.filename}
                onOpen={onOpenArtifact}
                embedded
              />
            )}
          </div>
          {/* 消息时间：气泡外右下角（流式期间不显示，完成后回显） */}
          {!message.streaming && (
            <div className="msg-time">{formatMessageTime(message.createdAt)}</div>
          )}
        </div>
      )}
    </div>
  );
});
