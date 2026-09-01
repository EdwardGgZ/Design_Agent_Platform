// 提示气泡：hover + focus 触发（延迟 150ms），portal 渲染避免被裁剪，
// 通过 aria-describedby 关联内容，供读屏读取。

import { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type { ReactNode } from 'react';
import { usePopoverPosition, type Placement } from './hooks/usePopoverPosition';
import { cx } from './cx';

export interface TooltipProps {
  content: ReactNode;
  placement?: Placement;
  delay?: number;
  children: ReactNode;
  className?: string;
}

export function Tooltip({
  content,
  placement = 'top',
  delay = 150,
  children,
  className,
}: TooltipProps) {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLSpanElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const timerRef = useRef<number | null>(null);
  const id = useId();
  const pos = usePopoverPosition(open, {
    triggerRef,
    contentRef,
    placement,
    offset: 6,
    onOutOfView: () => setOpen(false),
  });

  const show = () => {
    if (timerRef.current != null) window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(() => setOpen(true), delay);
  };
  const hide = () => {
    if (timerRef.current != null) window.clearTimeout(timerRef.current);
    timerRef.current = null;
    setOpen(false);
  };

  useEffect(
    () => () => {
      if (timerRef.current != null) window.clearTimeout(timerRef.current);
    },
    [],
  );

  return (
    <>
      <span
        ref={triggerRef}
        className={cx('da-tooltip-trigger', className)}
        aria-describedby={open ? id : undefined}
        onMouseEnter={show}
        onMouseLeave={hide}
        onFocus={show}
        onBlur={hide}
      >
        {children}
      </span>
      {open &&
        createPortal(
          <div
            ref={contentRef}
            id={id}
            role="tooltip"
            className="da-tooltip"
            style={{ position: 'fixed', top: pos?.top ?? -9999, left: pos?.left ?? -9999 }}
          >
            {content}
          </div>,
          document.body,
        )}
    </>
  );
}
