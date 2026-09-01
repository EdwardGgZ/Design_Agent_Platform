// 下拉菜单：与 Select 共用 useDismiss / usePopoverPosition 与 portal 策略，
// 用于「更多操作」（会话行菜单、顶栏密度切换等）。

import { useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type { ReactNode } from 'react';
import { MoreHorizontal } from 'lucide-react';
import { useDismiss } from './hooks/useDismiss';
import { usePopoverPosition } from './hooks/usePopoverPosition';
import { cx } from './cx';

export interface MenuItem {
  key: string;
  label: ReactNode;
  icon?: ReactNode;
  danger?: boolean;
  disabled?: boolean;
  onSelect: () => void;
}

export interface MenuProps {
  items: MenuItem[];
  /** 触发器的无障碍名称（必填，纯图标触发器）。 */
  label: string;
  /** 自定义触发器图标。 */
  icon?: ReactNode;
  size?: 'sm' | 'md';
  className?: string;
}

export function Menu({ items, label, icon, size = 'sm', className }: MenuProps) {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const close = () => setOpen(false);

  const pos = usePopoverPosition(open, {
    triggerRef,
    contentRef,
    placement: 'bottom',
    offset: 6,
    onOutOfView: close,
  });
  useDismiss(open, { contentRef, triggerRef, onClose: close });

  const select = (item: MenuItem) => {
    if (item.disabled) return;
    close();
    item.onSelect();
  };

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        className={cx('da-icon-btn', 'da-icon-btn--ghost', `da-icon-btn--${size}`, className)}
        onClick={() => setOpen((v) => !v)}
      >
        <span aria-hidden="true">{icon ?? <MoreHorizontal size={size === 'sm' ? 14 : 16} />}</span>
      </button>
      {open &&
        createPortal(
          <div
            ref={contentRef}
            role="menu"
            className="da-popover"
            style={{ position: 'fixed', top: pos?.top ?? -9999, left: pos?.left ?? -9999 }}
          >
            {items.map((item) => (
              <button
                key={item.key}
                type="button"
                role="menuitem"
                disabled={item.disabled}
                className={cx('da-menu-item', item.danger && 'is-danger', item.disabled && 'is-disabled')}
                onClick={() => select(item)}
              >
                {item.icon && (
                  <span className="da-menu-item__icon" aria-hidden="true">
                    {item.icon}
                  </span>
                )}
                <span className="da-menu-item__label">{item.label}</span>
              </button>
            ))}
          </div>,
          document.body,
        )}
    </>
  );
}
