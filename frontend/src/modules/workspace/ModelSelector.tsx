// 模型切换下拉（通用工作台：OpenHarness 主 agent 切模，双通道）。
// - 候选列表默认来自后端 GET /v1/sessions/model-types（后端读 MODELS 注册表），
//   加载失败时回退前端硬编码常量，保证下拉始终可用。
// - 无会话/新会话前：仅持久化选中值（da.model），建会话时注入 --model（通道①）
// - 会话空闲态：经 WS submit 提交 `/model <name>`（通道②），回执在消息流中展示，
//   前端乐观更新下拉显示态
// - busy（轮次进行中）：入口禁用
// UI 经 ui/Select 原语实现（portal + 键盘可达），替代原 CSS display 切换下拉。

import { useEffect, useMemo } from 'react';
import { useUiStore } from '../../store/uiStore';
import { DEFAULT_MODEL_LABEL } from '../../utils/model';
import { Select, Tooltip, type SelectOption } from '../../components/ui';

export interface ModelSelectorProps {
  /** busy / 只读时禁用切换入口。 */
  disabled: boolean;
  /**
   * 运行时切模回调（通道②）：返回是否已受理；未受理时不更新显示态。
   * 未选中会话时传 undefined，仅本地持久化。
   */
  onRuntimeSwitch?: (model: string) => boolean;
}

export function ModelSelector({ disabled, onRuntimeSwitch }: ModelSelectorProps) {
  const selectedModel = useUiStore((s) => s.selectedModel);
  const setSelectedModel = useUiStore((s) => s.setSelectedModel);
  const modelOptions = useUiStore((s) => s.modelOptions);
  const modelOptionsLoading = useUiStore((s) => s.modelOptionsLoading);
  const loadModelOptions = useUiStore((s) => s.loadModelOptions);

  // 挂载时拉取后端模型列表；失败时保持前端硬编码候选兜底
  useEffect(() => {
    void loadModelOptions();
  }, [loadModelOptions]);

  const options = useMemo<SelectOption[]>(
    () =>
      modelOptions.map((o) => ({
        // value 为 null 表示"后端默认"，原语内以 '' 表示（SelectOption.value 必为 string）
        value: o.value ?? '',
        label: o.label,
        description: o.description,
      })),
    [modelOptions],
  );

  // 未选中具体模型时展示的默认标签（后端默认模型的展示名）
  const defaultLabel =
    modelOptions.find((o) => o.value === selectedModel)?.label ??
    selectedModel ??
    DEFAULT_MODEL_LABEL;

  const handleChange = (v: string) => {
    const value = v === '' ? null : v;
    if (value === selectedModel) return;
    // 通道②：会话内切换到具体模型需先经 WS 受理（乐观更新，回执见消息流）；
    // 切回「默认模型」仅影响后续新建会话（运行中会话无对应命令语义）
    if (value && onRuntimeSwitch && !onRuntimeSwitch(value)) return;
    setSelectedModel(value);
  };

  return (
    <Tooltip
      content={disabled ? '轮次执行中，暂不可切换模型' : 'OpenHarness 主 agent 模型'}
    >
      <Select
        value={selectedModel ?? ''}
        onChange={handleChange}
        options={modelOptionsLoading ? [] : options}
        disabled={disabled || modelOptionsLoading}
        placeholder={modelOptionsLoading ? '模型列表加载中…' : defaultLabel}
        ariaLabel="模型切换"
        minWidth={220}
      />
    </Tooltip>
  );
}
