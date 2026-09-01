// 代码块渲染器（react-markdown 的 `pre` 覆盖）：显示语言标签与复制按钮。
// 样式复用 .markdown-body pre 与恒深代码令牌（--code-bg / --code-bar-bg），
// 不引入新色值；复制到剪贴板失败时静默（非安全上下文不可用）。

import { useMemo, useRef, useState, type ReactNode } from 'react';
import { Check, Copy } from 'lucide-react';
import { cx } from '../ui/cx';

interface CodeBlockProps {
  /** react-markdown 透传的子节点（通常是 <code> 元素）。 */
  children?: ReactNode;
  className?: string;
}

/** 从 `language-xxx` 类名推导语言名；未知返回 text。 */
function languageOf(className?: string): string {
  const m = /language-(\w+)/.exec(className ?? '');
  return m ? m[1] : 'text';
}

/** 递归提取代码纯文本（react-markdown 传入的是 React 元素树）。 */
function textOf(node: ReactNode): string {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  if (typeof node === 'object' && 'props' in node) {
    return textOf((node as { props?: { children?: ReactNode } }).props?.children);
  }
  return '';
}

export function CodeBlock({ children, className }: CodeBlockProps) {
  const codeRef = useRef<HTMLPreElement>(null);
  const [copied, setCopied] = useState(false);
  const language = useMemo(() => languageOf(className), [className]);

  const copy = async () => {
    // 用 innerText 保证换行与缩进与显示一致
    const text = codeRef.current?.innerText ?? textOf(children);
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // 剪贴板不可用（非安全上下文等）：静默失败，不打扰用户
    }
  };

  return (
    <div className="da-codeblock">
      <div className="da-codeblock__bar">
        <span className="da-codeblock__lang">{language}</span>
        <button type="button" className="da-codeblock__copy" onClick={() => void copy()}>
          {copied ? <Check size={12} /> : <Copy size={12} />}
          {copied ? '已复制' : '复制'}
        </button>
      </div>
      <pre ref={codeRef} className={cx('da-codeblock__body', className)}>
        {children}
      </pre>
    </div>
  );
}
