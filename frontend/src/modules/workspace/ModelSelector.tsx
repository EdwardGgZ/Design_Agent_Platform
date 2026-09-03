// 模型切换下拉（通用工作台：OpenHarness 主 agent 切模，双通道）。
// - 候选列表默认来自后端 GET /v1/sessions/model-types（后端读 MODELS 注册表），
//   加载失败时回退前端硬编码常量，保证下拉始终可用。
// - 无会话/新会话前：仅持久化选中值（da.model），建会话时注入 --model（通道①）
// - 会话空闲态：经 WS submit 提交 `/model <name>`（通道②），回执在消息流中展示，
//   前端乐观更新下拉显示态
// - busy（轮次进行中）：入口禁用

import { useEffect, useRef, useState } from 'react';
import { ChevronDown, Loader2 } from 'lucide-react';
import { useUiStore } from '../../store/uiStore';
import { DEFAULT_MODEL_LABEL } from '../../utils/model';
import { SelectPopup } from '../../components/Chat/SelectPopup';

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
  const modelSwitching = useUiStore((s) => s.modelSwitching);
  const setModelSwitching = useUiStore((s) => s.setModelSwitching);
  const modelOptions = useUiStore((s) => s.modelOptions);
  const modelOptionsLoading = useUiStore((s) => s.modelOptionsLoading);
  const loadModelOptions = useUiStore((s) => s.loadModelOptions);
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  // 挂载时拉取后端模型列表；失败时保持前端硬编码候选兜底
  useEffect(() => {
    void loadModelOptions();
  }, [loadModelOptions]);

  // 切换超时兜底：后端重建超时/网络异常时解除禁用，避免入口永久锁死
  useEffect(() => {
    if (!modelSwitching) return;
    const timer = window.setTimeout(() => setModelSwitching(false), 90_000);
    return () => window.clearTimeout(timer);
  }, [modelSwitching, setModelSwitching]);

  // 点击外部关闭下拉
  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as Node | null;
      // 浮层（Portal 到 body）不在 rootRef 内：命中其自身或内部选项时不算
      // 「外部点击」，让 click 正常派发（否则先关浮层 → 节点卸载 → click 丢失）
      if (target instanceof Element && target.closest('[data-select-popup="true"]')) return;
      if (rootRef.current && !rootRef.current.contains(target)) setOpen(false);
    };
    document.addEventListener('pointerdown', onPointerDown);
    return () => document.removeEventListener('pointerdown', onPointerDown);
  }, [open]);

  const currentLabel =
    modelOptions.find((o) => o.value === selectedModel)?.label ??
    selectedModel ??
    DEFAULT_MODEL_LABEL;

  const handleSelect = (value: string | null) => {
    setOpen(false);
    if (value === selectedModel) return;
    // 通道②：会话内切换到具体模型需先经 WS 受理（乐观更新，回执见消息流）；
    // 切回「默认模型」仅影响后续新建会话（运行中会话无对应命令语义）
    if (value && onRuntimeSwitch && !onRuntimeSwitch(value)) return;
    setSelectedModel(value);
    // 重建期间禁用入口，防止连续切换并发提交（后端已按 busy 互斥）
    if (value && onRuntimeSwitch) setModelSwitching(true);
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') setOpen(false);
  };

  return (
    <div ref={rootRef} style={{ display: 'inline-flex' }}>
      <button
        ref={triggerRef}
        type="button"
        className={`select-trigger${open ? ' active' : ''}`}
        disabled={disabled || modelSwitching}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label="模型切换"
        title={
          modelSwitching
            ? '模型切换中，请稍候…'
            : disabled
              ? '轮次执行中，暂不可切换模型'
              : 'OpenHarness 主 agent 模型'
        }
        onClick={() => setOpen((v) => !v)}
        onKeyDown={handleKeyDown}
        style={disabled || modelSwitching ? { opacity: 0.5, cursor: 'not-allowed' } : undefined}
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="select-trigger-icon">
          <path d="M12 2a4 4 0 0 1 4 4v1h1a3 3 0 0 1 3 3v7a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3v-7a3 3 0 0 1 3-3h1V6a4 4 0 0 1 4-4z" />
          <circle cx="9" cy="13" r="1" />
          <circle cx="15" cy="13" r="1" />
        </svg>
        {currentLabel}
        <ChevronDown size={13} className="select-caret" />
      </button>

      {/* 下拉浮层：SelectPopup 用 Portal + fixed 脱离 input-box 层叠上下文，
          使用独立 .select-popup 样式（与 .model-dropdown 同款视觉），避免被
          「.select-trigger .model-dropdown」后代选择器在 Portal 下失配。 */}
      <SelectPopup open={open} ariaLabel="模型候选" anchorRef={triggerRef}>
        {modelOptionsLoading ? (
          <div className="model-option" aria-disabled="true">
            <Loader2 size={13} className="spin" style={{ flexShrink: 0 }} />
            <span className="model-option-label">模型列表加载中…</span>
          </div>
        ) : (
          modelOptions.map((option) => (
            <div
              key={option.value ?? 'default'}
              role="option"
              aria-selected={option.value === selectedModel}
              className={`model-option${option.value === selectedModel ? ' active' : ''}`}
              onClick={(e) => {
                e.stopPropagation();
                handleSelect(option.value);
              }}
            >
              <span className="model-option-dot" />
              <span className="model-option-label">{option.label}</span>
            </div>
          ))
        )}
      </SelectPopup>
    </div>
  );
}
