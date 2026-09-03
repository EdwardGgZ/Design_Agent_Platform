// 执行过程分组（可折叠）：把一轮里连续的工具 / 技能调用收进一个「执行过程」
// 区域，默认折叠，执行中自动展开 —— 对话主体回归问答气泡，过程细节按需展开。
//
// 样式对齐「执行步骤列表优化.html」的 steps-card / steps-header / steps-body：
//   白底 + 1px 边框 + 16px 圆角 + 0 10px 30px 大阴影（与 HtmlPreview 卡片同一观感），
//   标题栏 16px 加粗 + 折叠箭头（收起时旋转 -90°）+ 右侧状态统计圆点。
// 内容维持原有：标题文案「正在执行… / 已执行 N 个步骤」，工具明细由 ToolCallCard 渲染。

import { memo, useEffect, useState } from 'react';
import { ChevronDown, Loader2 } from 'lucide-react';
import type { Message } from '../../types/conversation';
import { STEP_COLOR, ToolCallCard } from './ToolCallCard';

export const ProcessGroup = memo(function ProcessGroup({ items }: { items: Message[] }) {
  const [open, setOpen] = useState(false);
  const running = items.some((m) => m.kind === 'tool' && m.toolCall.status === 'running');

  // 执行中自动展开以呈现进度；结束后保持当前展开态，由用户自行折叠
  useEffect(() => {
    if (running) setOpen(true);
  }, [running]);

  const toolItems = items.filter((m) => m.kind === 'tool');
  const successCount = toolItems.filter((m) => m.toolCall.status === 'success').length;
  const errorCount = toolItems.filter((m) => m.toolCall.status === 'error').length;

  return (
    <div className="chat-col">
      <div
        style={{
          background: STEP_COLOR.surface,
          border: `1px solid ${STEP_COLOR.border}`,
          // 圆角 16→12、阴影同步减弱：嵌在 860px 对话列内，原型的悬浮卡片
          // 观感偏重。与 ToolCallCard 的 SIZE 一起构成统一的缩小档位。
          borderRadius: 12,
          boxShadow: '0 6px 18px rgba(22,28,45,0.08)',
          overflow: 'hidden',
        }}
      >
        {/* 标题栏（原型 .steps-header） */}
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          className="flex w-full items-center text-left transition-colors hover:bg-[#f7f8fa]"
          style={{
            gap: 10,
            // 与步骤行同一左内边距（16），纵向略收：原 16px 对标题行偏厚
            padding: '11px 16px',
            background: 'transparent',
            cursor: 'pointer',
            // 展开时才显示分隔线（收起时列表为空，底部边框由卡片圆角收口）
            borderBottom: open ? `1px solid ${STEP_COLOR.border}` : 'none',
          }}
        >
          {/* 折叠指示（原型 .toggle-ico：收起时旋转 -90°） */}
          <span
            className="flex flex-none"
            style={{
              color: STEP_COLOR.text3,
              transform: open ? 'none' : 'rotate(-90deg)',
              transition: 'transform .25s',
            }}
          >
            <ChevronDown size={14} />
          </span>
          {running && (
            <Loader2
              size={13}
              className="flex-none animate-spin"
              style={{ color: STEP_COLOR.accent }}
            />
          )}
          {/* 标题 16→13.5：与步骤行名称（13）形成层级，不再过分突出 */}
          <span style={{ fontSize: 13.5, fontWeight: 600, color: STEP_COLOR.text1 }}>
            {running ? '正在执行…' : `已执行 ${items.length} 个步骤`}
          </span>
          <div style={{ flex: 1 }} />
          {/* 状态统计（原型 .summary）：仅显示非零项，数据来自现有 status 字段。
              无结束时间，故不显示「总耗时」。 */}
          <div
            className="flex items-center gap-3"
            style={{ fontSize: 11.5, color: STEP_COLOR.text3 }}
          >
            {successCount > 0 && (
              <span className="flex items-center">
                <Dot color={STEP_COLOR.green} />
                成功 {successCount}
              </span>
            )}
            {errorCount > 0 && (
              <span className="flex items-center">
                <Dot color={STEP_COLOR.red} />
                失败 {errorCount}
              </span>
            )}
          </div>
        </button>

        {/* 步骤列表（原型 .steps-body）；末项不画分隔线 */}
        {open && (
          <div className="[&>*:last-child]:border-b-0">
            {toolItems.map((m) => (
              <ToolCallCard key={m.id} toolCall={m.toolCall} />
            ))}
          </div>
        )}
      </div>
    </div>
  );
});

/** 统计圆点（原型 .summary .dot：6×6）。 */
function Dot({ color }: { color: string }) {
  return (
    <span
      style={{
        display: 'inline-block',
        width: 6,
        height: 6,
        borderRadius: '50%',
        background: color,
        marginRight: 5,
      }}
    />
  );
}
