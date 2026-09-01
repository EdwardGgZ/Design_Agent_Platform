// 卡片容器：白底 + 圆角 + 阴影分档；可点击时自动具备 role/tabIndex/onKeyDown
//（修复 HomePage 卡片"有 role=button 但无键盘处理"的同类缺陷）。

import type { ReactNode } from 'react';
import { cx } from './cx';

export interface CardProps {
  padding?: 'none' | 'sm' | 'md' | 'lg';
  hoverable?: boolean;
  onClick?: () => void;
  /** 可点击卡片的无障碍名称（建议提供）。 */
  ariaLabel?: string;
  children?: ReactNode;
  className?: string;
  style?: React.CSSProperties;
}

export function Card({
  padding = 'md',
  hoverable = false,
  onClick,
  ariaLabel,
  children,
  className,
  style,
}: CardProps) {
  const interactive = typeof onClick === 'function';
  return (
    <div
      className={cx(
        'da-card',
        `da-card--${padding}`,
        hoverable && 'is-hoverable',
        interactive && 'is-clickable',
        className,
      )}
      style={style}
      role={interactive ? 'button' : undefined}
      tabIndex={interactive ? 0 : undefined}
      aria-label={interactive ? ariaLabel : undefined}
      onClick={onClick}
      onKeyDown={
        interactive
          ? (e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                onClick?.();
              }
            }
          : undefined
      }
    >
      {children}
    </div>
  );
}
