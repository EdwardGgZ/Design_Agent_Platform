// 搜索输入：基于 Input，内置搜索图标前缀与清除按钮。

import { Search } from 'lucide-react';
import type { InputHTMLAttributes } from 'react';
import { Input } from './Input';

export interface SearchInputProps
  extends Omit<InputHTMLAttributes<HTMLInputElement>, 'className' | 'size' | 'type'> {
  size?: 'sm' | 'md' | 'lg';
  /** 无可见 label 时的无障碍名称，默认「搜索」。 */
  ariaLabel?: string;
  className?: string;
  onClear?: () => void;
}

export function SearchInput({
  size = 'md',
  ariaLabel = '搜索',
  className,
  onClear,
  ...rest
}: SearchInputProps) {
  return (
    <Input
      type="search"
      size={size}
      ariaLabel={ariaLabel}
      className={className}
      clearable
      onClear={onClear}
      prefix={<Search size={14} />}
      {...rest}
    />
  );
}
