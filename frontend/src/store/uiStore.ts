// UI 全局状态：全局错误横幅、对话框可见性、侧栏。

import { create } from 'zustand';
import { listModelTypes } from '../api/sessions';
import { STORAGE_KEYS } from '../utils/constants';
import { DEFAULT_MODEL, OH_MODEL_OPTIONS, type ModelOption } from '../utils/model';

/** 执行策略（与 openharness 一一对应）：full_auto=全自动 / default=交互审批。 */
export type ExecutionPolicy = 'full_auto' | 'default';

export type BannerLevel = 'info' | 'warning' | 'error' | 'fatal';

export interface Banner {
  level: BannerLevel;
  text: string;
  /** fatal 级横幅不可手动关闭（如配额耗尽）。 */
  closable: boolean;
}

/** 瞬时 toast（区别于常驻横幅）：用于连接重连中 / 已恢复 / 后端错误等信号。 */
export type ToastLevel = 'info' | 'success' | 'error' | 'warning';

export interface ToastInput {
  level: ToastLevel;
  message: string;
  detail?: string;
  /** 常驻（不自动消失），直到被显式 dismiss 或同 id 覆盖。 */
  sticky?: boolean;
  /** 自动消失时长（ms），sticky 时忽略。 */
  duration?: number;
  /** 是否显示加载指示（如重连中）。 */
  spinner?: boolean;
  /** 是否显示右上角关闭按钮（sticky 且需手动关闭时保留；默认 true）。 */
  closable?: boolean;
  /** 稳定 id：相同 id 的新 toast 会原地替换而非堆叠（重连 toast 复用同一 id）。 */
  id?: string;
}

export interface Toast extends Required<Pick<ToastInput, 'level' | 'message'>> {
  id: string;
  detail?: string;
  sticky: boolean;
  duration: number;
  spinner: boolean;
  closable: boolean;
}

interface UiState {
  banner: Banner | null;
  settingsOpen: boolean;
  /** 移动端抽屉侧栏是否展开。 */
  sidebarOpen: boolean;
  /** OpenHarness 主 agent 当前选择模型（null=后端默认；`da.model` 持久化）。 */
  selectedModel: string | null;
  /** 执行策略（平台级持久化，跨会话保留；随创建会话一并下发）。 */
  executionPolicy: ExecutionPolicy;
  /** 模型候选列表：初始为前端硬编码兜底，加载成功后替换为后端列表。 */
  modelOptions: readonly ModelOption[];
  /** 是否已成功加载后端模型列表（防重复请求）。 */
  modelOptionsLoaded: boolean;
  /** 是否正在加载后端模型列表。 */
  modelOptionsLoading: boolean;
  /** 运行时模型切换进行中（/model 已提交、进程重建未完成）：禁用切换入口防并发提交。 */
  modelSwitching: boolean;
  /** 当前显示的瞬时 toast 列表。 */
  toasts: Toast[];
  showBanner: (level: BannerLevel, text: string, closable?: boolean) => void;
  dismissBanner: () => void;
  showToast: (input: ToastInput) => string;
  dismissToast: (id: string) => void;
  clearToasts: () => void;
  setSettingsOpen: (open: boolean) => void;
  setSidebarOpen: (open: boolean) => void;
  setSelectedModel: (model: string | null) => void;
  setModelSwitching: (switching: boolean) => void;
  setExecutionPolicy: (policy: ExecutionPolicy) => void;
  /** 从后端拉取模型列表（后端读 MODELS 注册表）；失败保留硬编码兜底。 */
  loadModelOptions: () => Promise<void>;
}

function genId(): string {
  return `toast-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function loadModel(): string | null {
  try {
    const saved = localStorage.getItem(STORAGE_KEYS.model);
    // 持久化值可能来自旧版本候选（如已下架的 glm5.1）：不在候选列表则回退默认
    if (saved && OH_MODEL_OPTIONS.some((o) => o.value === saved)) return saved;
  } catch {
    // ignore
  }
  return DEFAULT_MODEL;
}

const EXECUTION_POLICY_VALUES: ExecutionPolicy[] = ['full_auto', 'default'];

function loadPolicy(): ExecutionPolicy {
  try {
    const saved = localStorage.getItem(STORAGE_KEYS.executionPolicy);
    if (saved && EXECUTION_POLICY_VALUES.includes(saved as ExecutionPolicy)) {
      return saved as ExecutionPolicy;
    }
  } catch {
    // ignore
  }
  return 'full_auto';
}

export const useUiStore = create<UiState>((set, get) => ({
  banner: null,
  toasts: [],
  settingsOpen: false,
  sidebarOpen: false,
  selectedModel: loadModel(),
  executionPolicy: loadPolicy(),
  modelOptions: OH_MODEL_OPTIONS,
  modelOptionsLoaded: false,
  modelOptionsLoading: false,
  modelSwitching: false,
  showBanner: (level, text, closable = true) => set({ banner: { level, text, closable } }),
  dismissBanner: () => set({ banner: null }),
  showToast: (input) => {
    const id = input.id ?? genId();
    const toast: Toast = {
      id,
      level: input.level,
      message: input.message,
      detail: input.detail,
      sticky: input.sticky ?? false,
      duration: input.duration ?? 4000,
      spinner: input.spinner ?? false,
      closable: input.closable ?? true,
    };
    set((s) => {
      const idx = s.toasts.findIndex((t) => t.id === id);
      if (idx >= 0) {
        const next = s.toasts.slice();
        next[idx] = toast;
        return { toasts: next };
      }
      return { toasts: [...s.toasts, toast] };
    });
    // 测试可观测性钩子：记录所有 toast 事件，供 Playwright 断言（无需竞争时序）。
    if (typeof window !== 'undefined') {
      const w = window as unknown as { __toastLog?: Array<{ id: string; level: string; message: string }> };
      w.__toastLog ??= [];
      w.__toastLog.push({ id, level: toast.level, message: toast.message });
    }
    return id;
  },
  dismissToast: (id) => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
  clearToasts: () => set({ toasts: [] }),
  setSettingsOpen: (open) => set({ settingsOpen: open }),
  setSidebarOpen: (open) => set({ sidebarOpen: open }),
  setSelectedModel: (model) => {
    try {
      if (model) localStorage.setItem(STORAGE_KEYS.model, model);
      else localStorage.removeItem(STORAGE_KEYS.model);
    } catch {
      // ignore
    }
    set({ selectedModel: model });
  },
  setModelSwitching: (switching) => set({ modelSwitching: switching }),
  setExecutionPolicy: (policy) => {
    try {
      localStorage.setItem(STORAGE_KEYS.executionPolicy, policy);
    } catch {
      // ignore
    }
    set({ executionPolicy: policy });
  },
  loadModelOptions: async () => {
    if (get().modelOptionsLoaded) return;
    set({ modelOptionsLoading: true });
    try {
      const list = await listModelTypes();
      if (list.length > 0) {
        const options = list.map((m) => ({
          value: m.value,
          label: m.label,
          description: m.description,
        }));
        // 持久化选中值不在新列表（模型下架/更名）时回退，保证后续 --model 注入有效
        const cur = get().selectedModel;
        if (cur && !options.some((o) => o.value === cur)) {
          const next = options.some((o) => o.value === DEFAULT_MODEL)
            ? DEFAULT_MODEL
            : (options[0]?.value ?? null);
          get().setSelectedModel(next);
        }
        set({ modelOptions: options, modelOptionsLoaded: true, modelOptionsLoading: false });
        return;
      }
      set({ modelOptionsLoading: false });
    } catch {
      // 失败：保留前端硬编码候选兜底
      set({ modelOptionsLoading: false });
    }
  },
}));
