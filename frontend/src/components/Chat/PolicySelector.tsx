// 执行策略下拉（与 openharness 一一对应：full_auto 全自动 / default 交互审批）：
// 平台级持久化（跨会话保留，随创建会话一并下发）；
// 运行时切换不直接发命令——偏好随下一次会话提交静默生效（后端内部下发
// /permissions set，命令回显不暴露前端）。
// StartView（引导页）与输入栏共用，避免两处 UI 漂移；
// UI 经 ui/Select 原语实现（portal + 键盘可达）。

import { useUiStore, type ExecutionPolicy } from '../../store/uiStore';
import { Select, Tooltip, type SelectOption } from '../../components/ui';

const POLICY_OPTIONS: readonly SelectOption[] = [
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

  return (
    <Tooltip content="执行策略：全自动 / 交互审批（随下一次发送生效）">
      <Select
        value={policy}
        onChange={(v) => setPolicy(v as ExecutionPolicy)}
        options={[...POLICY_OPTIONS]}
        disabled={disabled}
        ariaLabel="执行策略"
        minWidth={140}
      />
    </Tooltip>
  );
}
