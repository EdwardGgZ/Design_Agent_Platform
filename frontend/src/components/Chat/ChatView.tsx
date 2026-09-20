// 对话视图（重设计 2026-08）：居中阅读列（消息 + 思考态）+ 底部悬浮输入卡。
// 失败轮的「编辑」入口在用户消息旁（MessageBubble），不再占用输入栏上方横条。

import { Loader2 } from 'lucide-react';
import type { ReactNode } from 'react';
import { useLocation } from 'react-router-dom';
import { getAgentByRoute } from '../../platform/registry';
import { useConversationStore } from '../../store/conversationStore';
import { useUiStore } from '../../store/uiStore';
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
  /** 历史回显拉取中（骨架提示条）。 */
  hydrating?: boolean;
  /** 历史回显失败信息（重试条）。 */
  hydrateError?: string | null;
  onRetryHydrate?: () => void;
  /** 输入栏底部工具插槽（模型切换 / 上传等，透传 InputBar）。 */
  inputTools?: ReactNode;
  /** 输入栏顶部插槽（已上传文档附件卡等，透传 InputBar topSlot）。 */
  inputTopSlot?: ReactNode;
  /** 点击对话内产物卡片展开右栏详情预览。 */
  onOpenArtifact?: (turnIndex: number) => void;
}

/**
 * 「思考中」占位，由 MessageList 以 trailing 插槽渲染在虚拟列表末尾、随消息
 * 一起滚动。父级已提供 860 列宽度与居中约束。
 *
 * 双形态（由 withIdentity 决定）：
 * - 该轮尚无任何智能体内容（正文/工具都还没出现，组头行也未插入消息流）时
 *   思考行充当「回复开始」标识 —— 首行头像 + 「设计智能体」，跳动点单独成行在其下；
 * - 智能体已开始回复（组头已入流）后，仅显示跳动点，不重复头像。
 *
 * 提示形态带一个固定的「生成回复中」文案 + 三个闪烁的跳动点，
 * 文案在生成回复过程中常态化展示（渲染条件由 MessageList trailing 插槽控制）。
 */
function ThinkingRow({ withIdentity }: { withIdentity: boolean }) {
  // hooks 必须无条件调用：本组件的 withIdentity 会在一次渲染 True、
  // 下一次 False 之间来回切换（助手产出内容前后），放在条件分支之后调用
  // 会导致同一次挂载内 hook 数量变化，触发「Rendered more hooks than
  // during the previous render」并使 React 卸载整棵子树。
  const agentAvatar = getAgentByRoute(useLocation().pathname)?.avatar || undefined;
  if (!withIdentity) {
    return (
      <div role="status">
        <div className="msg-thinking">
          <span className="msg-thinking-text">生成回复中</span>
          <span className="msg-thinking-dot" />
          <span className="msg-thinking-dot" />
          <span className="msg-thinking-dot" />
        </div>
      </div>
    );
  }
  return (
    <div role="status">
      {/* 两段式：首行同组头 TurnHeaderRow（头像 + 名字垂直居中并排）；
          跳动点单独成行、位于头像/名字下方，与名字文本左对齐
          （paddingLeft = 头像 32px + gap 6px）。头像不加 absolute 类。 */}
      <div className="msg-agent-row" style={{ minHeight: 34, alignItems: 'center' }}>
        <Avatar variant="agent" src={agentAvatar} />
        <span className="msg-agent-name" style={{ lineHeight: 1 }}>
          AI设计
        </span>
      </div>
      <div className="msg-thinking" style={{ paddingLeft: 38, marginTop: 6 }}>
        <span className="msg-thinking-text">生成回复中</span>
        <span className="msg-thinking-dot" />
        <span className="msg-thinking-dot" />
        <span className="msg-thinking-dot" />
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
  inputTopSlot,
  onOpenArtifact,
}: ChatViewProps) {
  const sid = session.session_id;
  const readonly = isReadonlySession(session);
  // 会话已释放状态（无操作驱逐 / 崩溃与超时收敛后的 COLD 收尾，同为 4001）：
  // 输入仍可用，提交即唤醒；提示条 + placeholder 引导
  const wsStatus = useWsStore((s) => (sid ? s.status[sid] : undefined));
  const evicted = wsStatus === 'evicted';
  // 会话可接收消息：仅 ready（就绪）与 evicted（提交即唤醒）放行。
  // 接入中（交接等待 / 历史回显 / 建连 / 恢复中）提交会被 REST 兜底 409
  // 拒绝或被后端排队 —— 直接禁用输入，与列表「接入中」琥珀点同一信号源。
  const canSubmit = wsStatus === 'ready' || evicted;
  // 模型切换中：后端 _busy=True（跨网关切换还会杀进程 + rehydrate），此刻提交
  // 必然被 busy 拒绝，而前端已乐观把该消息加入消息流且不会回滚 —— 表现为
  // 消息丢失 + 误导性「当前有轮次正在执行」提示。直接禁用输入优于让用户丢消息。
  const modelSwitching = useUiStore((s) => s.modelSwitching);
  const { pendingSid, requestClose, confirmClose, cancelClose } = useCloseSession();
  const editRetry = useConversationStore((s) => s.conversations[sid]?.editRetry ?? null);

  /** `/` 命令走统一分发表；非命令/未知命令走 submit。返回是否已受理（清空输入框）。 */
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
            会话已释放（容器已归还，上下文已存档），发送消息将自动唤醒，冷启动约需数十秒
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
              // 生成回复过程中常态化显示「生成回复中…」，不再按 streaming 隐藏：
              // 纯文本回复（无工具调用）期间最后一条 assistant 消息会持续处于
              // streaming 状态，若在此处 return null，纯文本消息下就不会出现
              // 指示（历史回归：只有工具执行阶段能看到省略号）。
              // 轮次结束（turnActive=false）即收尾隐藏。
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
                <ThinkingRow withIdentity={!hasContent} />
              );
            })()
          }
        />
      </div>
      <div className="chat-input-dock">
        {/* key={sid}：输入栏草稿是组件局部 state，不绑定会话时切换会话会被
            复用并带到新会话（甚至误发）。按会话重挂载即彻底隔离草稿、
            历史导航游标与预填（编辑重试）—— 草稿属会话私有，不跨会话保留。 */}
        <InputBar
          key={sid}
          disabled={readonly || !canSubmit || modelSwitching}
          turnActive={conversation.turnActive}
          history={conversation.inputHistory}
          onSubmit={handleSubmit}
          onInterrupt={conversation.interrupt}
          placeholder={
            readonly
              ? '会话已只读，仅可查看历史消息'
              : modelSwitching
                ? '模型切换中，请稍候…'
                : evicted
                  ? '会话已释放，发送消息将自动唤醒…'
                  : !canSubmit
                    ? '会话连接中，就绪后即可发送…'
                    : undefined
          }
          tools={inputTools}
          topSlot={inputTopSlot}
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
