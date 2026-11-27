// 原型生成模式选择器（默认 / 行内 PC / 行内移动）。
//
// 两处复用，语义不同：
//   - StartView：尚未创建会话，选择结果随建会话请求带出（generation_mode）；
//   - 会话页（0 轮）：会话已创建且参数已拼进模型启动参数，切换只能重建会话。
// 样式与交互保持一致，故抽成单一组件，宽度/外边距由调用方容器控制。

import { GENERATION_MODE_LABELS, type GenerationMode } from '../../types/session';
import './generationModeSelector.css';

/** 三档固定顺序：默认在前，PC 与移动端并列。 */
const MODE_ORDER: GenerationMode[] = ['default', 'pc', 'mobile'];

export interface GenerationModeSelectorProps {
  value: GenerationMode;
  onChange: (mode: GenerationMode) => void;
  disabled?: boolean;
  /** 左侧标签文案（两处一致，允许覆盖）。 */
  label?: string;
  /** 禁用态补充说明（如「会话已有内容，无法切换」）。 */
  disabledHint?: string;
}

export function GenerationModeSelector({
  value,
  onChange,
  disabled = false,
  label = '生成模式',
  disabledHint,
}: GenerationModeSelectorProps) {
  return (
    <div
      className="generation-mode-row"
      role="group"
      aria-label="原型生成模式"
      title={disabled && disabledHint ? disabledHint : undefined}
    >
      <span className="generation-mode-label">{label}</span>
      <div className="generation-mode-options">
        {MODE_ORDER.map((mode) => (
          <button
            key={mode}
            type="button"
            className={`generation-mode-option${value === mode ? ' active' : ''}`}
            aria-pressed={value === mode}
            disabled={disabled}
            onClick={() => onChange(mode)}
          >
            {GENERATION_MODE_LABELS[mode]}
          </button>
        ))}
      </div>
    </div>
  );
}
