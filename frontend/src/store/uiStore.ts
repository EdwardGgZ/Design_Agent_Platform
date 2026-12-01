// UI 全局状态：全局错误横幅、对话框可见性、侧栏。

import { create } from 'zustand';
import { listModelTypes } from '../api/sessions';
import { STORAGE_KEYS } from '../utils/constants';
import {
  DEFAULT_MODEL,
  OH_MODEL_OPTIONS,
  filterModelOptions,
  type ModelOption,
} from '../utils/model';
import type { GenerationMode } from '../types/session';

/** 执行策略（与 openharness 一一对应）：full_auto=全自动 / default=交互审批。 */
export type ExecutionPolicy = 'full_auto' | 'default';

/** 文生视频模块内视图（仅内存，不持久化；离开模块复位为默认 text-chart）。 */
export type VideoViewMode = 'text-chart' | 'person-scene';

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
  /**
   * 新建会话的默认模型（null=后端默认；`da.model` 持久化）。
   * 只在「尚无会话」（StartView）场景写入 —— 会话内切换不污染它，
   * 避免「A 会话切到 pro」导致后续所有新建会话都被动继承 pro。
   */
  defaultModel: string | null;
  /** 按 sessionType 独立持久化的新建会话默认模型（如生成页与编辑页各自记住偏好）。 */
  defaultModels: Record<string, string | null>;
  /**
   * 模型下拉的当前显示值（内存，不持久化）。
   * 无会话时随 `defaultModel`；选中会话时回显「该会话实际模型」
   * （后端 `Session.model`，来自 extra_args 的 `--model`）——
   * 这是「切换会话后下拉显示什么」的唯一真相，不会跨会话漂移。
   */
  selectedModel: string | null;
  /** 执行策略（平台级持久化，跨会话保留；随创建会话一并下发）。 */
  executionPolicy: ExecutionPolicy;
  /** 新建 UI 原型会话的默认生成模式（持久化；会话内不可切换）。 */
  generationMode: GenerationMode;
  /**
   * 文生视频模块内视图：「文字图表视频」（默认，现有三栏工作台）/
   * 「人物场景视频」（内嵌 .env 配置链接，见 utils/runtimeConfig）。
   * 仅内存不持久化；离开文生视频模块时由 AppHeader 复位为默认。
   */
  videoViewMode: VideoViewMode;
  /**
   * 「进入该会话时自动打开产物预览」的一次性请求（点击产物通知时写入）。
   * 值为会话 id，工作台挂载 / 会话切换时消费并清空 —— 用一次性请求而不是
   * 常驻布尔，避免用户手动关掉预览后又被下一次渲染重新打开。
   */
  artifactOpenRequest: string | null;
  requestArtifactOpen: (sid: string) => void;
  consumeArtifactOpen: () => void;
  /** 模型候选列表：初始为前端硬编码兜底，加载成功后替换为后端列表。 */
  modelOptions: readonly ModelOption[];
  /** 是否已成功加载后端模型列表（防重复请求）。 */
  modelOptionsLoaded: boolean;
  /** 是否正在加载后端模型列表。 */
  modelOptionsLoading: boolean;
  /** 运行时模型切换进行中（/model 已提交、进程重建未完成）：禁用切换入口防并发提交。 */
  modelSwitching: boolean;
  /**
   * 待定模型切换的回滚点：乐观更新前的 selectedModel（null 表示切换前为「默认模型」）。
   * 仅 modelSwitching 为 true 期间有意义；后端以 busy 拒绝切换时据此还原显示态，
   * 避免下拉 / localStorage 与后端实际模型永久不一致。
   */
  modelSwitchPrev: string | null;
  /** 当前显示的瞬时 toast 列表。 */
  toasts: Toast[];
  showBanner: (level: BannerLevel, text: string, closable?: boolean) => void;
  dismissBanner: () => void;
  showToast: (input: ToastInput) => string;
  dismissToast: (id: string) => void;
  clearToasts: () => void;
  setSettingsOpen: (open: boolean) => void;
  setSidebarOpen: (open: boolean) => void;
  /** 设置下拉显示值（会话内乐观更新 / 后端回显）。不写持久化默认值。 */
  setSelectedModel: (model: string | null) => void;
  /** 设置「新建会话默认模型」并按需同步显示值（持久化 `da.model`）。 */
  setDefaultModel: (model: string | null) => void;
  /** 读取指定 sessionType 的默认模型（优先本模块偏好，否则回退该模块可用列表首项）。 */
  getDefaultModelFor: (sessionType?: string | null) => string | null;
  /** 设置指定 sessionType 的默认模型并持久化到 `da.model.<sessionType>`。 */
  setDefaultModelFor: (sessionType: string, model: string | null) => void;
  setModelSwitching: (switching: boolean) => void;
  /** 记录一次运行时切换的回滚点（乐观更新前调用）。 */
  setModelSwitchPrev: (model: string | null) => void;
  setExecutionPolicy: (policy: ExecutionPolicy) => void;
  setGenerationMode: (mode: GenerationMode) => void;
  /** 切换文生视频模块内视图（仅内存，不持久化）。 */
  setVideoViewMode: (mode: VideoViewMode) => void;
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

function loadScopedModel(sessionType: string): string | null {
  try {
    const saved = localStorage.getItem(`${STORAGE_KEYS.model}.${sessionType}`);
    if (saved) return saved;
  } catch {
    // ignore
  }
  return null;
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

const GENERATION_MODE_VALUES: GenerationMode[] = ['default', 'pc', 'mobile'];

function loadGenerationMode(): GenerationMode {
  try {
    const saved = localStorage.getItem(STORAGE_KEYS.generationMode);
    if (saved && GENERATION_MODE_VALUES.includes(saved as GenerationMode)) {
      return saved as GenerationMode;
    }
  } catch {
    // ignore
  }
  return 'default';
}

export const useUiStore = create<UiState>((set, get) => ({
  banner: null,
  toasts: [],
  settingsOpen: false,
  sidebarOpen: false,
  // 启动时无选中会话：显示值即持久化的默认值，两者一致
  defaultModel: loadModel(),
  defaultModels: {},
  selectedModel: loadModel(),
  executionPolicy: loadPolicy(),
  generationMode: loadGenerationMode(),
  // 模块内视图默认「文字图表视频」：每次进入文生视频模块都从默认视图开始
  videoViewMode: 'text-chart',
  artifactOpenRequest: null,
  requestArtifactOpen: (sid) => set({ artifactOpenRequest: sid }),
  consumeArtifactOpen: () => set({ artifactOpenRequest: null }),
  modelOptions: OH_MODEL_OPTIONS,
  modelOptionsLoaded: false,
  modelOptionsLoading: false,
  modelSwitching: false,
  modelSwitchPrev: null,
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
  // 仅改显示值：会话内切换不应持久化为「新建会话默认值」
  //（否则 A 会话的临时切换会悄悄改掉后续所有新建会话的模型）。
  setSelectedModel: (model) => set({ selectedModel: model }),
  setDefaultModel: (model) => {
    try {
      if (model) localStorage.setItem(STORAGE_KEYS.model, model);
      else localStorage.removeItem(STORAGE_KEYS.model);
    } catch {
      // ignore
    }
    set((s) => ({
      defaultModel: model,
      // 显示值仍在跟随默认值（无会话态）时同步跟随；会话内显示值来自该会话，不覆盖
      selectedModel: s.selectedModel === s.defaultModel ? model : s.selectedModel,
    }));
  },
  getDefaultModelFor: (sessionType) => {
    const state = get();
    const allowed = filterModelOptions(state.modelOptions, sessionType);
    if (!sessionType) {
      if (state.defaultModel && allowed.some((o) => o.value === state.defaultModel)) {
        return state.defaultModel;
      }
      return allowed[0]?.value ?? state.defaultModel;
    }
    const scoped = state.defaultModels[sessionType] ?? loadScopedModel(sessionType);
    if (scoped && allowed.some((o) => o.value === scoped)) return scoped;
    if (state.defaultModel && allowed.some((o) => o.value === state.defaultModel)) {
      return state.defaultModel;
    }
    return allowed[0]?.value ?? null;
  },
  setDefaultModelFor: (sessionType, model) => {
    try {
      const key = `${STORAGE_KEYS.model}.${sessionType}`;
      if (model) localStorage.setItem(key, model);
      else localStorage.removeItem(key);
    } catch {
      // ignore
    }
    set((s) => ({
      defaultModels: { ...s.defaultModels, [sessionType]: model },
      selectedModel: model,
    }));
  },
  setModelSwitching: (switching) =>
    // 结束切换时一并清理回滚点：回滚点只在切换进行中有效
    set(switching ? { modelSwitching: true } : { modelSwitching: false, modelSwitchPrev: null }),
  setModelSwitchPrev: (model) => set({ modelSwitchPrev: model }),
  setExecutionPolicy: (policy) => {
    try {
      localStorage.setItem(STORAGE_KEYS.executionPolicy, policy);
    } catch {
      // ignore
    }
    set({ executionPolicy: policy });
  },
  setGenerationMode: (mode) => {
    try {
      localStorage.setItem(STORAGE_KEYS.generationMode, mode);
    } catch {
      // ignore
    }
    set({ generationMode: mode });
  },
  setVideoViewMode: (mode) => set({ videoViewMode: mode }),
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
          multimodal: m.multimodal,
          sessionTypes: m.session_types ?? [],
        }));
        // 持久化默认值不在新列表（模型下架/更名）时回退，保证后续 --model 注入有效
        const cur = get().defaultModel;
        if (cur && !options.some((o) => o.value === cur)) {
          const next = options.some((o) => o.value === DEFAULT_MODEL)
            ? DEFAULT_MODEL
            : (options[0]?.value ?? null);
          get().setDefaultModel(next);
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
