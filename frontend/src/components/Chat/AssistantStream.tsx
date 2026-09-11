// 流式助手回复渲染（task 8.4）：react-markdown（GFM 表格/删除线/任务列表）+ 流式打字光标。
// 批量 flush（50ms/384 字符）在 useWebSocket 的 StreamBuffer 完成，
// 这里只负责渲染已 flush 的文本。
//
// 思考型模型会把推理过程内联成 `<think>…</think>`：先按段切开（见
// utils/thinkSegments）—— 思考段（ThinkBlock）是灰色折叠框，渲染在正文
// 气泡**之外**（思考过程不是给用户的正式输出，不该占气泡、也不该被
// 气泡的背景/圆角框住）；正文段（AssistantBody）才在气泡内走 Markdown。

import { memo, useDeferredValue, useMemo, useState } from 'react';
import { ChevronDown } from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { MarkdownLink } from './MarkdownLink';
import { splitThinkSegments, type ContentSegment } from '../../utils/thinkSegments';

// 链接统一走 MarkdownLink（新窗口 + noopener，B5）
const mdComponents = { a: MarkdownLink };

/**
 * 按「思考段 / 正文段」切分助手文本（供气泡层分别安置）。
 *
 * 长文本流式期间用 deferred 值降优先级，避免 Markdown 重渲染阻塞输入响应（C2）。
 */
export function useThinkSegments(text: string): {
  segments: ContentSegment[];
  thinks: ContentSegment[];
  bodies: ContentSegment[];
} {
  const deferredText = useDeferredValue(text);
  const segments = useMemo(() => splitThinkSegments(deferredText), [deferredText]);
  const thinks = useMemo(() => segments.filter((s) => s.kind === 'think'), [segments]);
  const bodies = useMemo(() => segments.filter((s) => s.kind === 'text'), [segments]);
  return { segments, thinks, bodies };
}

/** 正文段渲染（气泡内）：Markdown + 流式打字光标。 */
export const AssistantBody = memo(function AssistantBody({
  segments,
  streaming,
}: {
  segments: ContentSegment[];
  streaming: boolean;
}) {
  return (
    <div className={`markdown-body text-sm leading-relaxed ${streaming ? 'typing-cursor' : ''}`}>
      {segments.map((seg, i) => (
        <ReactMarkdown key={i} remarkPlugins={[remarkGfm]} components={mdComponents}>
          {seg.text}
        </ReactMarkdown>
      ))}
    </div>
  );
});

/**
 * 思考内容块（可折叠）：始终默认收起，点击展开 / 收起。
 * （尾标到达前思考内容以正文流式显示，尾标到达后整段进入本块，无需自动开合。）
 */
export function ThinkBlock({ text }: { text: string }) {
  const [open, setOpen] = useState(false);

  return (
    <div className="msg-think">
      <button
        type="button"
        className="msg-think-head"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <span className={`msg-think-caret${open ? ' open' : ''}`}>
          <ChevronDown size={12} />
        </span>
        思考过程
      </button>
      {open && <div className="msg-think-body">{text}</div>}
    </div>
  );
}
