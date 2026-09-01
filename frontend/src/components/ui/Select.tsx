// 受控下拉选择：portal 渲染（不被 overflow 裁剪、不被 Modal 遮挡，层级用
// --z-popover）+ 完整键盘操作（↑↓ / Home / End / Enter / Space / Esc / Tab）。
// 替代原 `.select-trigger + .model-dropdown` 的 CSS display 切换实现。

import { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, ChevronDown } from 'lucide-react';
import { useDismiss } from './hooks/useDismiss';
import { usePopoverPosition } from './hooks/usePopoverPosition';
import { cx } from './cx';

export interface SelectOption {
  value: string;
  label: string;
  /** 右侧辅助说明（如模型描述）。 */
  description?: string;
  disabled?: boolean;
}

export interface SelectProps {
  value: string | null;
  onChange: (value: string) => void;
  options: SelectOption[];
  disabled?: boolean;
  size?: 'sm' | 'md';
  placeholder?: string;
  /** 选项层最小宽度。 */
  minWidth?: number;
  ariaLabel?: string;
  className?: string;
}

export function Select({
  value,
  onChange,
  options,
  disabled = false,
  size = 'sm',
  placeholder = '请选择',
  minWidth = 200,
  ariaLabel,
  className,
}: SelectProps) {
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(-1);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const listId = useId();

  const close = () => {
    setOpen(false);
    setActiveIndex(-1);
  };

  const pos = usePopoverPosition(open, {
    triggerRef,
    contentRef,
    placement: 'bottom',
    offset: 6,
    onOutOfView: close,
  });
  useDismiss(open, { contentRef, triggerRef, onClose: close });

  const selected = options.find((o) => o.value === value) ?? null;

  // 键盘导航时把当前项滚入可视区
  useEffect(() => {
    if (!open || activeIndex < 0) return;
    const el = listRef.current?.children[activeIndex] as HTMLElement | undefined;
    el?.scrollIntoView({ block: 'nearest' });
  }, [open, activeIndex]);

  const openList = () => {
    if (disabled) return;
    setActiveIndex(Math.max(0, options.findIndex((o) => o.value === value)));
    setOpen(true);
  };

  const move = (delta: number) => {
    if (options.length === 0) return;
    let next = activeIndex;
    for (let i = 0; i < options.length; i += 1) {
      next = (next + delta + options.length) % options.length;
      if (!options[next].disabled) break;
    }
    setActiveIndex(next);
  };

  const commit = (index: number) => {
    const opt = options[index];
    if (!opt || opt.disabled) return;
    onChange(opt.value);
    close();
    triggerRef.current?.focus();
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (disabled) return;
    if (!open) {
      if (e.key === 'Enter' || e.key === ' ' || e.key === 'ArrowDown') {
        e.preventDefault();
        openList();
      }
      return;
    }
    switch (e.key) {
      case 'ArrowDown':
        e.preventDefault();
        move(1);
        break;
      case 'ArrowUp':
        e.preventDefault();
        move(-1);
        break;
      case 'Home':
        e.preventDefault();
        setActiveIndex(options.findIndex((o) => !o.disabled));
        break;
      case 'End':
        e.preventDefault();
        setActiveIndex(options.length - 1);
        break;
      case 'Enter':
      case ' ':
        e.preventDefault();
        commit(activeIndex);
        break;
      case 'Tab':
        close();
        break;
      default:
        break;
      // Esc 由 useDismiss 统一处理
    }
  };

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={cx('da-select-trigger', `da-select-trigger--${size}`, open && 'is-open', className)}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-label={ariaLabel}
        disabled={disabled}
        onClick={() => (open ? close() : openList())}
        onKeyDown={onKeyDown}
      >
        <span className={cx('da-select-trigger__label', !selected && 'is-placeholder')}>
          {selected?.label ?? placeholder}
        </span>
        <ChevronDown size={14} className="da-select-trigger__caret" aria-hidden="true" />
      </button>
      {open &&
        createPortal(
          <div
            ref={contentRef}
            className="da-popover"
            style={{
              position: 'fixed',
              top: pos?.top ?? -9999,
              left: pos?.left ?? -9999,
              minWidth,
            }}
          >
            <ul ref={listRef} id={listId} role="listbox" className="da-select-list">
              {options.map((opt, i) => {
                const isSelected = opt.value === value;
                return (
                  <li key={opt.value} role="presentation">
                    <div
                      role="option"
                      aria-selected={isSelected}
                      aria-disabled={opt.disabled || undefined}
                      className={cx(
                        'da-select-option',
                        i === activeIndex && 'is-active',
                        isSelected && 'is-selected',
                        opt.disabled && 'is-disabled',
                      )}
                      onMouseEnter={() => !opt.disabled && setActiveIndex(i)}
                      onClick={() => commit(i)}
                    >
                      <span className="da-select-option__label">{opt.label}</span>
                      {opt.description && (
                        <span className="da-select-option__desc">{opt.description}</span>
                      )}
                      {isSelected && (
                        <Check size={14} className="da-select-option__check" aria-hidden="true" />
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>,
          document.body,
        )}
    </>
  );
}
