// 徽标原语：状态与计数展示（tone 五档 + 可选状态点）。

import type { ReactNode } from 'react';
import { cx } from './cx';

export type BadgeTone = 'neutral' | 'accent' | 'success' | 'warning' | 'error';

export interface BadgeProps {
  tone?: BadgeTone;
  size?: 'sm' | 'md';
  /** 前置状态点（如会话 live 态）。 */
  dot?: boolean;
  children?: ReactNode;
  className?: string;
  /** 无障碍补充文案（纯计数徽标建议提供）。 */
  title?: string;
}

export function Badge({
  tone = 'neutral',
  size = 'md',
  dot = false,
  children,
  className,
  title,
}: BadgeProps) {
  return (
    <span
      className={cx('da-badge', `da-badge--${tone}`, `da-badge--${size}`, className)}
      title={title}
    >
      {dot && <span className="da-badge__dot" aria-hidden="true" />}
      {children}
    </span>
  );
}
