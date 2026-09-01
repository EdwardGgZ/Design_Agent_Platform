// 标签页：role=tablist / tab / tabpanel 语义 + ←→ 键盘导航，
// variant: underline（页面级 tab）| pill（面板内分段切换）。

import { useRef } from 'react';
import type { ReactNode } from 'react';
import { cx } from './cx';

export interface TabItem {
  key: string;
  label: ReactNode;
  /** 计数徽标（如个人空间各分类数量）。 */
  count?: number;
  disabled?: boolean;
}

export interface TabsProps {
  items: TabItem[];
  value: string;
  onChange: (key: string) => void;
  variant?: 'underline' | 'pill';
  ariaLabel?: string;
  className?: string;
}

export function Tabs({
  items,
  value,
  onChange,
  variant = 'underline',
  ariaLabel,
  className,
}: TabsProps) {
  const listRef = useRef<HTMLDivElement>(null);

  const move = (delta: number) => {
    const idx = items.findIndex((i) => i.key === value);
    if (idx < 0) return;
    for (let i = 1; i <= items.length; i += 1) {
      const next = items[(idx + delta * i + items.length * i) % items.length];
      if (next && !next.disabled) {
        onChange(next.key);
        const el = listRef.current?.querySelector<HTMLElement>(
          `[data-tab-key="${next.key}"]`,
        );
        el?.focus();
        return;
      }
    }
  };

  return (
    <div
      ref={listRef}
      role="tablist"
      aria-label={ariaLabel}
      className={cx('da-tabs', `da-tabs--${variant}`, className)}
      onKeyDown={(e) => {
        if (e.key === 'ArrowRight') {
          e.preventDefault();
          move(1);
        } else if (e.key === 'ArrowLeft') {
          e.preventDefault();
          move(-1);
        }
      }}
    >
      {items.map((item) => {
        const active = item.key === value;
        return (
          <button
            key={item.key}
            type="button"
            role="tab"
            data-tab-key={item.key}
            aria-selected={active}
            aria-controls={`tabpanel-${item.key}`}
            id={`tab-${item.key}`}
            tabIndex={active ? 0 : -1}
            disabled={item.disabled}
            className={cx('da-tab', active && 'is-active', item.disabled && 'is-disabled')}
            onClick={() => !item.disabled && onChange(item.key)}
          >
            <span className="da-tab__label">{item.label}</span>
            {item.count != null && <span className="da-tab__count">{item.count}</span>}
          </button>
        );
      })}
    </div>
  );
}
