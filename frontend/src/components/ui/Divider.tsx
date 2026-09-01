// 分隔线：水平 / 垂直，纯装饰（aria-hidden）。

import { cx } from './cx';

export interface DividerProps {
  orientation?: 'horizontal' | 'vertical';
  /** 间距档位（作用于外边距）。 */
  spacing?: 'sm' | 'md' | 'lg';
  className?: string;
}

export function Divider({
  orientation = 'horizontal',
  spacing = 'md',
  className,
}: DividerProps) {
  return (
    <span
      aria-hidden="true"
      className={cx(
        'da-divider',
        `da-divider--${orientation}`,
        `da-divider--${spacing}`,
        className,
      )}
    />
  );
}
