// 执行过程分组（可折叠）：把一轮里连续的工具 / 技能调用收进一个「执行过程」
// 区域，默认折叠，执行中自动展开 —— 对话主体回归问答气泡，过程细节按需展开。

import { memo, useEffect, useState } from 'react';
import { ChevronRight, Loader2 } from 'lucide-react';
import type { Message } from '../../types/conversation';
import { ToolCallCard } from './ToolCallCard';

export const ProcessGroup = memo(function ProcessGroup({ items }: { items: Message[] }) {
  const [open, setOpen] = useState(false);
  const running = items.some((m) => m.kind === 'tool' && m.toolCall.status === 'running');

  // 执行中自动展开以呈现进度；结束后保持当前展开态，由用户自行折叠
  useEffect(() => {
    if (running) setOpen(true);
  }, [running]);

  return (
    <div className="chat-col">
      <div className="msg-process">
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          className="msg-process-head"
        >
          <ChevronRight size={12} className={`msg-process-caret${open ? ' open' : ''}`} />
          {running && <Loader2 size={12} className="msg-process-spin" />}
          <span className="msg-process-label">
            {running ? '正在执行…' : `已执行 ${items.length} 个步骤`}
          </span>
        </button>
        {open && (
          <div className="msg-process-body">
            {items.map((m) =>
              m.kind === 'tool' ? <ToolCallCard key={m.id} toolCall={m.toolCall} /> : null,
            )}
          </div>
        )}
      </div>
    </div>
  );
});
