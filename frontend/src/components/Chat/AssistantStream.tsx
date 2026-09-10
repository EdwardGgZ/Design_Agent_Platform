// 流式助手回复渲染（task 8.4）：react-markdown（GFM 表格/删除线/任务列表）+ 流式打字光标。
// 批量 flush（50ms/384 字符）在 useWebSocket 的 StreamBuffer 完成，
// 这里只负责渲染已 flush 的文本。
//
// 思考型模型会把推理过程内联成 `<think>…</think>`：先按段切开，思考段以
// 可折叠的灰色小字块展示（见 utils/thinkSegments），正文段才走 Markdown。

import { memo, useDeferredValue, useEffect, useMemo, useRef, useState } from 'react';
import { ChevronDown } from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { MarkdownLink } from './MarkdownLink';
import { splitThinkSegments } from '../../utils/thinkSegments';

// 链接统一走 MarkdownLink（新窗口 + noopener，B5）
const mdComponents = { a: MarkdownLink };

export const AssistantStream = memo(function AssistantStream({
  text,
  streaming,
}: {
  text: string;
  streaming: boolean;
}) {
  // 长文本流式期间 Markdown 重渲染降优先级，避免阻塞输入响应（C2）
  const deferredText = useDeferredValue(text);
  const segments = useMemo(() => splitThinkSegments(deferredText), [deferredText]);
  return (
    <div className={`markdown-body text-sm leading-relaxed ${streaming ? 'typing-cursor' : ''}`}>
      {segments.map((seg, i) =>
        seg.kind === 'think' ? (
          <ThinkBlock key={i} text={seg.text} streaming={streaming} />
        ) : (
          <ReactMarkdown key={i} remarkPlugins={[remarkGfm]} components={mdComponents}>
            {seg.text}
          </ReactMarkdown>
        ),
      )}
    </div>
  );
});

/**
 * 思考内容块（可折叠）：默认收起，思考进行中自动展开呈现进度，
 * 思考结束自动收起 —— 长篇推理不长期占屏，用户可随时手动展开 / 收起。
 *
 * 折叠范式同 ProcessGroup（执行过程）：caret 收起时旋转 -90°，
 * 手动交互后不再被自动逻辑覆盖（userToggled 保护）。
 */
function ThinkBlock({ text, streaming }: { text: string; streaming: boolean }) {
  const [open, setOpen] = useState(streaming);
  const userToggled = useRef(false);

  // streaming 由 true → false 即思考段结束（尾标到达 / 轮次完结）
  useEffect(() => {
    if (userToggled.current) return;
    setOpen(streaming);
  }, [streaming]);

  return (
    <div className="msg-think">
      <button
        type="button"
        className="msg-think-head"
        aria-expanded={open}
        onClick={() => {
          userToggled.current = true;
          setOpen((v) => !v);
        }}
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
