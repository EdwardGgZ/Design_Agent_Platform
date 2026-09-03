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

/**
 * 「思考中」占位，由 MessageList 以 trailing 插槽渲染在虚拟列表末尾、随消息
 * 一起滚动。父级已提供 860 列宽度与居中约束。
 *
 * 双形态（由 withIdentity 决定）：
 * - 该轮尚无任何智能体内容（正文/工具都还没出现，组头行也未插入消息流）时
 *   思考行充当「回复开始」标识 —— 显示头像 + 「设计智能体」 + 思考中；
 * - 智能体已开始回复（组头已入流）后，仅显示跳动点 + 思考中，不重复头像。
 */
function ThinkingRow({ text, withIdentity }: { text: string; withIdentity: boolean }) {
  if (!withIdentity) {
    return (
      <div role="status">
        <div className="msg-thinking">
          <span className="msg-thinking-dot" />
          <span className="msg-thinking-dot" />
          <span className="msg-thinking-dot" />
          <span className="msg-thinking-text">{text}</span>
        </div>
      </div>
    );
  }
  const agentAvatar = getAgentByRoute(useLocation().pathname)?.avatar || undefined;
  return (
    <div role="status">
      {/* 结构同消息组头（TurnHeaderRow）：头像 + 名字 + 下方思考指示，
          flex 排列（头像不加 absolute 类，见 Avatar 组件注释） */}
      <div className="msg-agent-row" style={{ minHeight: 38 }}>
        <Avatar variant="agent" src={agentAvatar} />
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
      {/* 思考行（ThinkingRow）与正常消息的头像都悬在列左缘外 26px：
          不在此处加 overflow-x-clip —— 那会把头像裁掉（曾导致「看不到
          智能体头像」）。头像可见性由聊天区宽度保证（≥886px 时列居中后
          左侧留白 ≥26px）。极窄聊天区（<886px）头像左缘会贴边被裁，
          属可接受的降级。 */}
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
          // 思考行作为消息流末尾：渲染在滚动区内、紧跟最后一条消息。
          // withIdentity：该轮（最后一条 user 消息之后）尚未出现任何智能体
          // 内容时思考行带头像+名字（充当回复开始标识）；否则纯思考中。
          trailing={
            !readonly && !hydrating && (() => {
              const msgs = conversation.messages;
              const lastMsg = msgs[msgs.length - 1];
              // 文本是否正在流式输出以 store 的 streaming 字段为准（append 置
              // true、收到 delta.final/assistant_complete 置 false），而非 text
              // 非空 —— 文本段完结（final 已到）但本轮仍在活动（模型可能继续
              // 调工具或输出下一段）时，应显示思考中而不是停在光标处。
              const assistantStreaming = lastMsg?.kind === 'assistant' && lastMsg.streaming;
              if (assistantStreaming) return null;
              if (!conversation.turnActive && session.status !== 'creating') return null;
              // 从末尾向前找最后一条 user；其后再无任何智能体内容 → withIdentity
              let i = msgs.length - 1;
              while (i >= 0 && msgs[i].kind !== 'user') i--;
              let hasContent = false;
              for (let j = i + 1; j < msgs.length; j++) {
                const k = msgs[j];
                if (k.kind !== 'system' && k.kind !== 'user') {
                  hasContent = true;
                  break;
                }
              }
              return (
                <ThinkingRow
                  text={session.status === 'creating' ? '正在准备会话…' : '思考中…'}
                  withIdentity={!hasContent}
                />
              );
            })()
          }
        />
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
