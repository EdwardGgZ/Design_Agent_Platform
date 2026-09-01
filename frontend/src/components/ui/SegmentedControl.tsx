// 分段控件：Tabs 的 pill 变体，用于面板内视图切换（如产物预览「预览 / 源码」）。

import { Tabs, type TabItem } from './Tabs';
import { cx } from './cx';

export interface SegmentedControlProps {
  items: TabItem[];
  value: string;
  onChange: (key: string) => void;
  ariaLabel?: string;
  className?: string;
}

export function SegmentedControl({
  items,
  value,
  onChange,
  ariaLabel,
  className,
}: SegmentedControlProps) {
  return (
    <Tabs
      items={items}
      value={value}
      onChange={onChange}
      variant="pill"
      ariaLabel={ariaLabel}
      className={cx('da-segmented', className)}
    />
  );
}
