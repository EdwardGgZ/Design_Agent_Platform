// 图标按钮：方形（sm 28 / md 32 / lg 36），label 必填并映射为 aria-label，
// 保证纯图标控件对读屏可用。

import type { ButtonHTMLAttributes, ReactNode } from 'react';
import { cx } from './cx';

export interface IconButtonProps
  extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'className' | 'aria-label' | 'children'> {
  /** 无障碍名称（必填）。 */
  label: string;
  icon: ReactNode;
  variant?: 'solid' | 'ghost' | 'danger';
  size?: 'sm' | 'md' | 'lg';
  /** 选中态（如预览面板开关）。 */
  active?: boolean;
  className?: string;
}

export function IconButton({
  label,
  icon,
  variant = 'ghost',
  size = 'md',
  active = false,
  className,
  disabled,
  type = 'button',
  ...rest
}: IconButtonProps) {
  return (
    <button
      type={type}
      aria-label={label}
      disabled={disabled}
      className={cx(
        'da-icon-btn',
        `da-icon-btn--${variant}`,
        `da-icon-btn--${size}`,
        active && 'is-active',
        className,
      )}
      {...rest}
    >
      <span aria-hidden="true">{icon}</span>
    </button>
  );
}
