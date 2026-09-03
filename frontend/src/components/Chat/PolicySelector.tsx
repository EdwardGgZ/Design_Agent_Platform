// 执行策略下拉（与 openharness 一一对应：full_auto 全自动 / default 交互审批）：
// 平台级持久化（跨会话保留，随创建会话一并下发）；
// 运行时切换不直接发命令——偏好随下一次会话提交静默生效（后端内部下发
// /permissions set，命令回显不暴露前端）。
// 交互参考 ppt_agent：紧凑下拉 + 上弹菜单，不占用输入区空间。
// StartView（引导页）与输入栏共用，避免两处 UI 漂移。

import { useEffect, useRef, useState } from 'react';
import { ChevronDown, ShieldCheck } from 'lucide-react';
import { useUiStore } from '../../store/uiStore';
import type { ExecutionPolicy } from '../../store/uiStore';
import { SelectPopup } from './SelectPopup';

const POLICY_OPTIONS: ReadonlyArray<{ value: ExecutionPolicy; label: string }> = [
  { value: 'full_auto', label: '全自动' },
  { value: 'default', label: '交互审批' },
];

export interface PolicySelectorProps {
  /** busy / 只读时禁用切换入口。 */
  disabled: boolean;
}

export function PolicySelector({ disabled }: PolicySelectorProps) {
  const policy = useUiStore((s) => s.executionPolicy);
  const setPolicy = useUiStore((s) => s.setExecutionPolicy);
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  // 点击外部关闭下拉
  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as Node | null;
      // 浮层（Portal 到 body）不在 rootRef 内：命中其自身或内部选项时不算外部点击
      if (target instanceof Element && target.closest('[data-select-popup="true"]')) return;
      if (rootRef.current && !rootRef.current.contains(target)) setOpen(false);
    };
    document.addEventListener('pointerdown', onPointerDown);
    return () => document.removeEventListener('pointerdown', onPointerDown);
  }, [open]);

  const current = POLICY_OPTIONS.find((o) => o.value === policy) ?? POLICY_OPTIONS[0];

  const select = (value: ExecutionPolicy) => {
    setOpen(false);
    setPolicy(value);
  };

  return (
    <div ref={rootRef} style={{ display: 'inline-flex' }}>
      <button
        ref={triggerRef}
        type="button"
        className={`select-trigger${open ? ' active' : ''}`}
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label="执行策略"
        title="执行策略：全自动 / 交互审批（随下一次发送生效）"
        onClick={() => setOpen((v) => !v)}
        style={disabled ? { opacity: 0.5, cursor: 'not-allowed' } : undefined}
      >
        <ShieldCheck size={14} />
        {current.label}
        <ChevronDown size={13} className="select-caret" />
      </button>

      {/* 下拉浮层：与模型下拉同一实现（SelectPopup），视觉与行为统一 */}
      <SelectPopup open={open} ariaLabel="执行策略" anchorRef={triggerRef}>
        {POLICY_OPTIONS.map((option) => (
          <div
            key={option.value}
            role="option"
            aria-selected={option.value === policy}
            className={`model-option${option.value === policy ? ' active' : ''}`}
            onClick={(e) => {
              e.stopPropagation();
              select(option.value);
            }}
          >
            <span className="model-option-dot" />
            {option.label}
          </div>
        ))}
      </SelectPopup>
    </div>
  );
}
