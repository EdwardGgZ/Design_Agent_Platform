// 统一空态：图标 + 标题 + 说明 + 可选行动按钮。
// 用于空列表、搜索无结果、加载失败（失败场景需自行保证 role=alert 语义）。

import type { ReactNode } from 'react';
import { cx } from './cx';

export interface EmptyStateProps {
  icon?: ReactNode;
  title: string;
  description?: ReactNode;
  /** 行动入口（如「新建会话」「清除搜索」）。 */
  action?: ReactNode;
  /** 紧凑模式（用于面板内窄空间）。 */
  compact?: boolean;
  /** 无障碍角色（加载失败等需要播报的场景传 'alert'）。 */
  role?: 'alert' | 'status';
  className?: string;
}

export function EmptyState({
  icon,
  title,
  description,
  action,
  compact = false,
  role,
  className,
}: EmptyStateProps) {
  return (
    <div className={cx('da-empty', compact && 'da-empty--compact', className)} role={role}>
      {icon && (
        <span className="da-empty__icon" aria-hidden="true">
          {icon}
        </span>
      )}
      <div className="da-empty__title">{title}</div>
      {description && <div className="da-empty__desc">{description}</div>}
      {action && <div className="da-empty__action">{action}</div>}
    </div>
  );
}
