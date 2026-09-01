// 消息列表（task 8.2）：@tanstack/react-virtual 虚拟滚动 +
// 新消息自动吸底（用户上翻时暂停吸底）。

import { useEffect, useMemo, useRef } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import type { Message } from '../../types/conversation';
import type { ApprovalReply } from '../../types/ws';
import { MessageBubble } from './MessageBubble';
import { ProcessGroup } from './ProcessGroup';
import { HIDDEN_TOOLS } from './ToolCallCard';

/** 渲染行：普通消息各自成行；连续的工具调用聚合为一个可折叠的「执行过程」组。 */
type Row =
  | { kind: 'single'; id: string; message: Message }
  | { kind: 'process'; id: string; items: Message[] };

function toRows(messages: Message[]): Row[] {
  const rows: Row[] = [];
  for (const m of messages) {
    // 只读类内部操作（文件浏览 / 搜索）不进入对话流，也避免撑出空的过程组
    if (m.kind === 'tool' && HIDDEN_TOOLS.has(m.toolCall.toolName)) continue;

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

export function MessageList({
  messages,
  sid,
  onOpenArtifact,
  onApprove,
}: {
  messages: Message[];
  sid: string;
  /** 点击产物卡片展开右栏详情预览（透传 MessageBubble → ArtifactCard）。 */
  onOpenArtifact?: (turnIndex: number) => void;
  /** 智能体提问卡片提交回答（透传 MessageBubble → QuestionCard）。 */
  onApprove: (requestId: string, allowed: boolean, reply?: ApprovalReply, answer?: string) => boolean;
}) {
  const parentRef = useRef<HTMLDivElement>(null);
  /** 用户是否停留在底部（决定新消息是否自动吸底）。 */
  const pinnedRef = useRef(true);

  const rows = useMemo(() => toRows(messages), [messages]);

  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => parentRef.current,
    estimateSize: () => 72,
    overscan: 8,
    getItemKey: (index) => rows[index].id,
  });

  const handleScroll = () => {
    const el = parentRef.current;
    if (!el) return;
    pinnedRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  };

  // 新消息 / 流式追加时吸底
  const lastMessage = messages[messages.length - 1];
  useEffect(() => {
    if (!pinnedRef.current || messages.length === 0) return;
    virtualizer.scrollToIndex(messages.length - 1, { align: 'end' });
  }, [messages.length, lastMessage, virtualizer]);

  if (messages.length === 0) {
    return (
      <div className="chat-messages text-muted flex flex-1 items-center justify-center text-sm">
        发送第一条消息开始对话
      </div>
    );
  }

  return (
    <div ref={parentRef} onScroll={handleScroll} className="chat-messages min-h-0 flex-1">
      <div className="relative w-full" style={{ height: virtualizer.getTotalSize() }}>
        {virtualizer.getVirtualItems().map((item) => {
          const row = rows[item.index];
          return (
            <div
              key={item.key}
              ref={virtualizer.measureElement}
              data-index={item.index}
              className="absolute top-0 left-0 w-full"
              style={{ transform: `translateY(${item.start}px)` }}
            >
              {row.kind === 'process' ? (
                <ProcessGroup items={row.items} />
              ) : (
                <MessageBubble
                  message={row.message}
                  sid={sid}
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
