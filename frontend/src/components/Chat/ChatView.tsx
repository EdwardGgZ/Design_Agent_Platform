// 对话视图（重设计 2026-08）：居中阅读列（消息 + 思考态）+ 底部悬浮输入卡。
// 失败轮的「编辑」入口在用户消息旁（MessageBubble），不再占用输入栏上方横条。

import { Loader2 } from 'lucide-react';
import type { ReactNode } from 'react';
import { useLocation } from 'react-router-dom';
import { getAgentByRoute } from '../../platform/registry';
import { useConversationStore } from '../../store/conversationStore';
import { useWsStore } from '../../store/wsStore';
import type { Session } from '../../types/session';
import { isReadonlySession } from '../../types/session';
import { dispatchSlashCommand } from '../../utils/slashCommands';
import type { UseConversationResult } from '../../hooks/useConversation';
import { useCloseSession } from '../../hooks/useCloseSession';
import { ConfirmDialog } from '../Common/ConfirmDialog';
import { Avatar } from './Avatar';
import { InputBar } from './InputBar';
import { MessageList } from './MessageList';
import { TodoPanel } from './TodoPanel';

export interface ChatViewProps {
  session: Session;
  conversation: UseConversationResult;
  /** 历史回显拉取中（F2.5 骨架提示条）。 */
  hydrating?: boolean;
  /** 历史回显失败信息（F2.5 重试条）。 */
  hydrateError?: string | null;
  onRetryHydrate?: () => void;
  /** 输入栏底部工具插槽（模型切换 / 上传等，透传 InputBar）。 */
  inputTools?: ReactNode;
  /** 点击对话内产物卡片展开右栏详情预览。 */
  onOpenArtifact?: (turnIndex: number) => void;
}

/** 「思考中」占位：头像 + 跳动指示（非气泡），与居中列对齐。 */
function ThinkingRow({ text }: { text: string }) {
  const agentAvatar = getAgentByRoute(useLocation().pathname)?.avatar || undefined;
  return (
    <div className="chat-col msg-agent-row" role="status">
      <Avatar variant="agent" fallback="设计" src={agentAvatar} className="thinking" />
      <div className="msg-agent-wrap">
        <span className="msg-agent-name">设计智能体</span>
        <div className="msg-thinking">
          <span className="msg-thinking-dot" />
          <span className="msg-thinking-dot" />
          <span className="msg-thinking-dot" />
          <span className="msg-thinking-text">{text}</span>
        </div>
      </div>
    </div>
  );
}

export function ChatView({
  session,
  conversation,
  hydrating = false,
  hydrateError = null,
  onRetryHydrate,
  inputTools,
  onOpenArtifact,
}: ChatViewProps) {
  const sid = session.session_id;
  const readonly = isReadonlySession(session);
  // 无操作驱逐状态：输入仍可用，提交即唤醒；提示条 + placeholder 引导
  const wsStatus = useWsStore((s) => (sid ? s.status[sid] : undefined));
  const evicted = wsStatus === 'evicted';
  const { pendingSid, requestClose, confirmClose, cancelClose } = useCloseSession();
  const editRetry = useConversationStore((s) => s.conversations[sid]?.editRetry ?? null);

  /** `/` 命令走统一分发表（D3）；非命令/未知命令走 submit。返回是否已受理（清空输入框）。 */
  const handleSubmit = (text: string): boolean => {
    if (
      text.startsWith('/') &&
      dispatchSlashCommand(text, {
        interrupt: () => conversation.interrupt(),
        clearView: () => conversation.clearMessages(),
        requestClose: () => requestClose(sid),
        showHelp: (help) => useConversationStore.getState().addSystemMessage(sid, 'info', help),
      })
    ) {
      return true;
    }
    return conversation.submit(text);
  };

  return (
    <div className="chat-main">
      <TodoPanel markdown={conversation.todoMarkdown} />
      <div className="chat-body">
        {hydrating && (
          <div className="chat-hint" role="status">
            <Loader2 size={13} className="animate-spin" />
            正在加载历史消息…
          </div>
        )}
        {hydrateError && !hydrating && (
          <div className="chat-hint error" role="alert">
            <span>{hydrateError}</span>
            {onRetryHydrate && (
              <button type="button" onClick={onRetryHydrate} className="chat-hint-retry">
                重试
              </button>
            )}
          </div>
        )}
        {evicted && (
          <div className="chat-hint" role="status">
            会话已因长时间无操作释放（容器已归还），发送消息将自动唤醒，冷启动约需数十秒
          </div>
        )}
        <MessageList
          messages={conversation.messages}
          sid={sid}
          onOpenArtifact={onOpenArtifact}
          onApprove={conversation.approve}
        />
        {!readonly && !hydrating && (() => {
          const lastMsg = conversation.messages[conversation.messages.length - 1];
          const assistantStreaming = lastMsg?.kind === 'assistant' && lastMsg.text.trim().length > 0;
          if (assistantStreaming) return null;
          if (!conversation.turnActive && session.status !== 'creating') return null;
          return (
            <ThinkingRow
              text={session.status === 'creating' ? '正在准备会话…' : '思考中…'}
            />
          );
        })()}
      </div>
      <div className="chat-input-dock">
        <InputBar
          disabled={readonly}
          turnActive={conversation.turnActive}
          history={conversation.inputHistory}
          onSubmit={handleSubmit}
          onInterrupt={conversation.interrupt}
          placeholder={
            readonly
              ? '会话已只读，仅可查看历史消息'
              : evicted
                ? '会话已释放，发送消息将自动唤醒…'
                : undefined
          }
          tools={inputTools}
          prefill={editRetry}
        />
      </div>
      <ConfirmDialog
        open={pendingSid !== null}
        title="关闭会话"
        message="确认关闭当前会话？关闭后不可再对话，历史消息与文件仍可查看。"
        confirmLabel="关闭会话"
        onConfirm={confirmClose}
        onCancel={cancelClose}
      />
    </div>
  );
}
