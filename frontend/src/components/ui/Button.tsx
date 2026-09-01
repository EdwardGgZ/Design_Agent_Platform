// 按钮原语：variant × size 矩阵 + 五态（hover / active / focus-visible / disabled / loading）。
// 样式落在 styles/components.css 的 `.da-btn*` 段，全部走设计令牌。

import type { ButtonHTMLAttributes, ReactNode } from 'react';
import { cx } from './cx';

export type ButtonVariant = 'primary' | 'secondary' | 'ghost' | 'danger' | 'link';
export type ButtonSize = 'sm' | 'md' | 'lg';

export interface ButtonProps
  extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'className' | 'children'> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  /** 加载态：显示 Spinner、置 aria-busy 并阻止点击。 */
  loading?: boolean;
  fullWidth?: boolean;
  /** 左侧图标（loading 时被 Spinner 取代）。 */
  icon?: ReactNode;
  children?: ReactNode;
  className?: string;
}

export function Button({
  variant = 'secondary',
  size = 'md',
  loading = false,
  fullWidth = false,
  icon,
  children,
  className,
  disabled,
  type = 'button',
  ...rest
}: ButtonProps) {
  return (
    <button
      type={type}
      className={cx(
        'da-btn',
        `da-btn--${variant}`,
        `da-btn--${size}`,
        fullWidth && 'da-btn--block',
        loading && 'is-loading',
        className,
      )}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      {...rest}
    >
      {loading ? (
        <span className="da-spinner" aria-hidden="true" />
      ) : icon ? (
        <span className="da-btn__icon" aria-hidden="true">
          {icon}
        </span>
      ) : null}
      {children != null && <span className="da-btn__label">{children}</span>}
    </button>
  );
}
