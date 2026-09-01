// 骨架屏占位：加载态替代"spinner + 文字"，避免数据到达时布局跳动。
// shimmer 动画受 prefers-reduced-motion 覆盖（见 base.css）。

import { cx } from './cx';

export interface SkeletonProps {
  variant?: 'text' | 'rect' | 'circle';
  /** 显式宽度（text 变体默认撑满）。 */
  width?: number | string;
  height?: number | string;
  /** text 变体的行数（>1 时渲染多行，最后一行短一些更像正文）。 */
  lines?: number;
  className?: string;
}

export function Skeleton({
  variant = 'text',
  width,
  height,
  lines = 1,
  className,
}: SkeletonProps) {
  const style = (isLast: boolean) => ({
    width: width ?? (variant === 'text' && isLast ? '60%' : undefined),
    height: height ?? (variant === 'text' ? '1em' : undefined),
  });

  if (variant === 'text' && lines > 1) {
    return (
      <span className={cx('da-skeleton-group', className)} aria-hidden="true">
        {Array.from({ length: lines }, (_, i) => (
          <span
            key={i}
            className="da-skeleton da-skeleton--text"
            style={style(i === lines - 1)}
          />
        ))}
      </span>
    );
  }

  return (
    <span
      aria-hidden="true"
      className={cx('da-skeleton', `da-skeleton--${variant}`, className)}
      style={style(false)}
    />
  );
}
