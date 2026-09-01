// 输入原语：尺寸三档 + 前缀插槽 + 错误态 + 可清除。
// label / aria-label 至少提供一个，保证读屏可用。

import type { InputHTMLAttributes, ReactNode } from 'react';
import { useId } from 'react';
import { cx } from './cx';

// 注：Omit 掉 `prefix` —— HTML 全局属性 prefix 为 string，与图标插槽类型冲突
export interface InputProps
  extends Omit<
    InputHTMLAttributes<HTMLInputElement>,
    'className' | 'size' | 'children' | 'prefix'
  > {
  size?: 'sm' | 'md' | 'lg';
  /** 前缀内容（图标等）。 */
  prefix?: ReactNode;
  status?: 'error';
  /** 显示清除按钮（需受控使用）。 */
  clearable?: boolean;
  onClear?: () => void;
  label?: string;
  /** 无可见 label 时必填。 */
  ariaLabel?: string;
  className?: string;
}

export function Input({
  size = 'md',
  prefix,
  status,
  clearable = false,
  onClear,
  label,
  ariaLabel,
  className,
  value,
  disabled,
  id,
  ...rest
}: InputProps) {
  const autoId = useId();
  const inputId = id ?? autoId;
  const showClear = clearable && !disabled && value !== undefined && String(value).length > 0;

  return (
    <div className={cx('da-input-wrap', `da-input-wrap--${size}`, className)}>
      {label && (
        <label className="da-input-label" htmlFor={inputId}>
          {label}
        </label>
      )}
      <div
        className={cx('da-input', status === 'error' && 'is-error', disabled && 'is-disabled')}
      >
        {prefix && (
          <span className="da-input__prefix" aria-hidden="true">
            {prefix}
          </span>
        )}
        <input
          id={inputId}
          className="da-input__el"
          disabled={disabled}
          aria-label={ariaLabel ?? (label ? undefined : inputId)}
          aria-invalid={status === 'error' || undefined}
          value={value}
          {...rest}
        />
        {showClear && (
          <button
            type="button"
            className="da-input__clear"
            aria-label="清除"
            onClick={onClear}
          >
            ×
          </button>
        )}
      </div>
    </div>
  );
}
