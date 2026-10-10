// 消息列表（task 8.2）：@tanstack/react-virtual 虚拟滚动 +
// 新消息自动吸底（用户上翻时暂停吸底）。

import { useEffect, useLayoutEffect, useMemo, useRef, type ReactNode } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import { useLocation } from 'react-router-dom';
import type { Message } from '../../types/conversation';
import type { ApprovalReply } from '../../types/ws';
import { getAgentByRoute } from '../../platform/registry';
import { isBlankText } from '../../utils/text';
import { artifactOrdinal, extractArtifactTurns } from '../../modules/workspace/artifactTurns';
import { Avatar } from './Avatar';
import { MessageBubble } from './MessageBubble';
import { ProcessGroup } from './ProcessGroup';
import { HIDDEN_TOOLS } from './ToolCallCard';

/**
 * 渲染行：
 * - single   普通消息各自成行（用户 / 系统提示 / 审批 / 提问 / 助手正文）
 * - header   轮次组头：紧跟某条用户消息之后、该轮第一个智能体内容之前的
 *            「头像 + 设计智能体」标识行 —— 一个用户回合只出现一次。
 *            轮内的工具过程与助手正文不再重复显示头像与名字。
 * - process  连续的工具调用聚合为一个可折叠的「执行过程」组。
 */
type Row =
  | { kind: 'single'; id: string; message: Message }
  | { kind: 'header'; id: string }
  | { kind: 'process'; id: string; items: Message[] };

function toRows(messages: Message[]): Row[] {
  const rows: Row[] = [];
  /** 当前用户回合是否尚未插入组头（遇下一条 user 重置，遇智能体内容消费）。 */
  let needHeader = false;

  for (const m of messages) {
    // 只读类内部操作（文件浏览 / 搜索）不进入对话流，也避免撑出空的过程组
    if (m.kind === 'tool' && HIDDEN_TOOLS.has(m.toolCall.toolName)) continue;
    // 空/纯空白助手消息（无正文或只有空格换行等，且非流式）不渲染 ——
    // 不消费 needHeader，否则后续真正的智能体内容（如工具步骤）会缺失组头
    if (m.kind === 'assistant' && !m.streaming && isBlankText(m.text)) continue;

    // 用户消息：开始新回合，渲染用户气泡（右侧）
    if (m.kind === 'user') {
      rows.push({ kind: 'single', id: m.id, message: m });
      needHeader = true;
      continue;
    }
    // 系统提示：全局性提示行（非智能体回复内容），独立渲染，不消费组头
    if (m.kind === 'system') {
      rows.push({ kind: 'single', id: m.id, message: m });
      continue;
    }

    // ── 智能体内容（助手正文 / 工具调用 / 审批 / 提问）──
    // 若本回合尚无组头，先插入（紧随用户消息之后、该轮首个智能体内容之前）
    if (needHeader) {
      rows.push({ kind: 'header', id: `turn-header-${m.id}` });
      needHeader = false;
    }

    if (m.kind !== 'tool') {
      rows.push({ kind: 'single', id: m.id, message: m });
      continue;
    }
    const last = rows[rows.length - 1];
    if (last?.kind === 'process') {
      last.items.push(m);
    } else {
      rows.push({ kind: 'process', id: `process-${m.id}`, items: [m] });
    }
  }
  return rows;
}

/** 轮次组头行：头像（悬在列左缘外 10px 间隙）+「设计智能体」名字。 */
function TurnHeaderRow() {
  // 智能体头像（能力域可配置；未配置时 Avatar 回退为文字徽标「设计」）
  const agentAvatar = getAgentByRoute(useLocation().pathname)?.avatar || undefined;
  return (
    <div className="chat-col">
      {/* 组头：头像与名字并排（.msg-agent-row 的 flex + gap 控制间距）。
          注意头像不能加 absolute/left 偏移类 —— .msg-avatar 的 position 定义在
          非 @layer 的 demo.css，优先级恒高于 Tailwind utilities 的 .absolute，
          偏移 left 会照常生效导致头像错位（曾出现巨大间隙的根因）。 */}
      <div
        className="msg-agent-row"
        style={{ minHeight: 34, alignItems: 'center' }}
      >
        <Avatar variant="agent" src={agentAvatar} />
        <span className="msg-agent-name" style={{ lineHeight: 1 }}>
          AI设计
        </span>
      </div>
    </div>
  );
}

export function MessageList({
  messages,
  sid,
  onOpenArtifact,
  onApprove,
  trailing,
}: {
  messages: Message[];
  sid: string;
  /** 点击产物卡片展开右栏详情预览（透传 MessageBubble → ArtifactCard）。 */
  onOpenArtifact?: (turnIndex: number) => void;
  /** 智能体提问卡片提交回答（透传 MessageBubble → QuestionCard）。 */
  onApprove: (requestId: string, allowed: boolean, reply?: ApprovalReply, answer?: string) => boolean;
  /**
   * 消息流末尾的追加内容（如「思考中」占位），渲染在滚动容器内、虚拟列表
   * 之后，因而紧跟最后一条消息并随消息一起滚动。
   * 此前思考行渲染在滚动区之外，会被钉在输入框上方、与消息流脱节。
   */
  trailing?: ReactNode;
}) {
  const parentRef = useRef<HTMLDivElement>(null);
  /** 用户是否停留在底部（决定新消息是否自动吸底）。 */
  const pinnedRef = useRef(true);

  const rows = useMemo(() => toRows(messages), [messages]);
  // 产物序列（升序轮次）：供内嵌产物卡展示「第 N 轮」（产物序号）而非会话轮次，
  // 与右栏预览面板的轮次口径保持一致（部分轮不产出产物时不会误导）。
  const artifactTurns = useMemo(() => extractArtifactTurns(messages), [messages]);
  // 思考行作为虚拟列表的最后一项，紧跟消息流末尾（即用户最新输入之后）。
  // 仍由 virtualizer 管理位置（而非作为虚拟容器的兄弟节点）—— 后者依赖
  // totalSize，而「执行过程」折叠框展开时高度从 ~30px 突变到 200px+，
  // measureElement 重测前 totalSize 偏小，思考行会上移盖住步骤框。
  const hasTrailing = Boolean(trailing);
  const TRAILING_KEY = '__trailing__';
  const trailingIndex = rows.length; // 思考行的虚拟索引 = 行数（末尾）
  const itemCount = rows.length + (hasTrailing ? 1 : 0);

  const virtualizer = useVirtualizer({
    count: itemCount,
    getScrollElement: () => parentRef.current,
    // 思考行高度固定感强，给一个贴近的估算值；消息行沿用 72
    estimateSize: (index) => (hasTrailing && index === trailingIndex ? 44 : 72),
    overscan: 8,
    getItemKey: (index) =>
      hasTrailing && index === trailingIndex ? TRAILING_KEY : rows[index].id,
  });

  const handleScroll = () => {
    const el = parentRef.current;
    if (!el) return;
    pinnedRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  };

  // 新消息 / 流式追加时吸底（滚到含思考行在内的最后一项）
  const lastMessage = messages[messages.length - 1];
  useEffect(() => {
    if (!pinnedRef.current || itemCount === 0) return;
    virtualizer.scrollToIndex(itemCount - 1, { align: 'end' });
  }, [itemCount, lastMessage, virtualizer]);

  // 把滚动条实测宽度写入 CSS 变量 --chat-scrollbar-w，供输入框侧补偿右内边距。
  // 原因：.chat-messages 有 overflow-y:auto，滚动条会占据内容区宽度（Windows
  // 的 thin 滚动条约 10px），使消息列比输入框窄；用户气泡右缘因此比输入框
  // 右缘靠左，差值恰为滚动条宽度（视觉上像「对齐到了头像左缘」）。
  // 滚动条只压缩右缘、不影响左缘，故输入框只需 padding-right 补同等值。
  // offsetWidth - clientWidth 即滚动条宽度（含左右，此处仅有纵向滚动条）。
  useLayoutEffect(() => {
    const el = parentRef.current;
    // 变量作用域限定在页面根节点，避免污染全局（多个能力域共用同一类名）
    const host = (el?.closest('.page-detail') as HTMLElement | null) ?? document.documentElement;
    if (!el) {
      // 空消息时渲染的是占位 div（无 ref、无滚动条）
      host.style.setProperty('--chat-scrollbar-w', '0px');
      return;
    }
    const measure = () => {
      host.style.setProperty('--chat-scrollbar-w', `${el.offsetWidth - el.clientWidth}px`);
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => {
      ro.disconnect();
      host.style.setProperty('--chat-scrollbar-w', '0px');
    };
  }, [messages.length === 0]);

  if (messages.length === 0) {
    return (
      <div className="chat-messages text-muted flex flex-1 flex-col items-center justify-center text-sm">
        {trailing ? (
          // 有思考占位时优先展示（如「正在准备会话…」），仍保持 860 列内对齐
          <div className="relative w-full max-w-[860px] self-stretch">{trailing}</div>
        ) : (
          '发送第一条消息开始对话'
        )}
      </div>
    );
  }

  return (
    <div ref={parentRef} onScroll={handleScroll} className="chat-messages min-h-0 flex-1 overflow-x-clip">
      {/* self-stretch 是关键：.chat-messages 是 flex column，align-items
          默认 stretch 会被 mx-auto 抑制（CSS 规范：auto margin 在交叉轴上
          优先于 stretch），导致容器收缩到内容宽、虚拟行 width:100% 撑开
          容器、消息列实际宽度远超 860 —— 用户气泡也跟着被拉宽、与列错位。
          显式 self-stretch 重新拿到 stretch 优先级，容器先填满父级内容区，
          再被 max-w-[860px] 限到 860、由 mx-auto 在面板 > 900px 时居中。
          在面板 < 900px 时（max-w 不生效），容器仍 stretch 填满，与
          .chat-messages 的 padding 限宽自然一致 —— 不再依赖 mx-auto。 */}
      <div
        className="relative w-full max-w-[860px] mx-auto self-stretch"
        style={{ height: virtualizer.getTotalSize() }}
      >
        {virtualizer.getVirtualItems().map((item) => {
          // 末尾的思考行：作为虚拟项渲染，位置由 virtualizer 管理，
          // 紧跟消息流末尾（用户最新输入之后），不会因「执行过程」折叠框
          // 展开导致的高度变化而与步骤框重叠
          if (hasTrailing && item.index === trailingIndex) {
            return (
              <div
                key={item.key}
                ref={virtualizer.measureElement}
                data-index={item.index}
                className="absolute top-0 left-0 w-full"
                style={{ transform: `translateY(${item.start}px)` }}
              >
                {trailing}
              </div>
            );
          }
          const row = rows[item.index];
          if (!row) return null;
          return (
            <div
              key={item.key}
              ref={virtualizer.measureElement}
              data-index={item.index}
              className="absolute top-0 left-0 w-full"
              style={{ transform: `translateY(${item.start}px)` }}
            >
              {row.kind === 'header' ? (
                <TurnHeaderRow />
              ) : row.kind === 'process' ? (
                <ProcessGroup items={row.items} />
              ) : (
                <MessageBubble
                  message={row.message}
                  sid={sid}
                  artifactRound={
                    row.message.kind === 'assistant' && row.message.hasArtifact
                      ? artifactOrdinal(artifactTurns, row.message.turnIndex)
                      : undefined
                  }
                  onOpenArtifact={onOpenArtifact}
                  onApprove={onApprove}
                />
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
