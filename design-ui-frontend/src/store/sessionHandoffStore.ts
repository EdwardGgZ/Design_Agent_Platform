// 会话交接闸门（switch-handoff gate）：
// 「切走即释放」语义下，旧会话的 deactivate（按主动中断终止轮次 → 存档
// MinIO → 归还容器）在后端是耗时操作，槽位直到 sup.deactivate 返回才空出。
// 新会话的 WS 若在释放落地前建连，会撞上后端并发准入（租户配额
// tenant_max_concurrent）→ error 帧 QUOTA_EXCEEDED / CAPACITY_FULL + close(3001)，
// 用户侧表现为「明明只有一并发，却报超并发」。
//
// 闸门把两件事强制串行：释放未确认 → 新会话 WS 不建连；确认落地 → 立即放行建连。
// 闸门带兜底超时（RELEASE_GATE_MAX_MS）：无论释放请求成败，到点强制开闸，
// 绝不把新会话永久挡在门外（错误态仍由后端准入层裁决与 UI 提示）。

import { create } from 'zustand';
import { CREATE_GATE_MAX_MS, RELEASE_GATE_MAX_MS } from '../utils/constants';

interface HandoffState {
  /** 正在释放中的会话 id → 闸门开启时刻（ms）。 */
  pending: Record<string, number>;
  /**
   * 新建会话请求进行中（创建未落地）：期间同样不得自动建连。
   * 新建语义是"切换到新会话"——旧会话若在释放完成后被 effect 重新建连
   * （cold + resume → 后端 re-arm），会把刚让出的并发槽位抢回去，随后的
   * 创建请求就会撞并发准入（误报超并发）。
   */
  creating: boolean;
  /** 开启闸门（幂等；重复 begin 只刷新兜底计时）。 */
  begin: (sid: string) => void;
  /** 关闭闸门（幂等）。 */
  end: (sid: string) => void;
  /** 标记新建会话进行中 / 结束。 */
  setCreating: (creating: boolean) => void;
  /** 全清（账户切换 / 会话列表重置）。 */
  clear: () => void;
}

/** 兜底定时器：sid → timeout id（模块级，不进 state，避免触发订阅）。 */
const gateTimers = new Map<string, number>();

/** 新建闸门兜底定时器：创建流程异常也不能把建连永久挡住。 */
let createTimer: number | null = null;

export const useSessionHandoffStore = create<HandoffState>((set) => ({
  pending: {},
  creating: false,
  begin: (sid) => {
    const prev = gateTimers.get(sid);
    if (prev !== undefined) window.clearTimeout(prev);
    gateTimers.set(
      sid,
      window.setTimeout(() => {
        gateTimers.delete(sid);
        set((state) => {
          if (!(sid in state.pending)) return state;
          const next = { ...state.pending };
          delete next[sid];
          return { pending: next };
        });
      }, RELEASE_GATE_MAX_MS),
    );
    set((state) =>
      sid in state.pending ? state : { pending: { ...state.pending, [sid]: Date.now() } },
    );
  },
  end: (sid) => {
    const timer = gateTimers.get(sid);
    if (timer !== undefined) {
      window.clearTimeout(timer);
      gateTimers.delete(sid);
    }
    set((state) => {
      if (!(sid in state.pending)) return state;
      const next = { ...state.pending };
      delete next[sid];
      return { pending: next };
    });
  },
  setCreating: (creating) => {
    if (createTimer !== null) {
      window.clearTimeout(createTimer);
      createTimer = null;
    }
    if (creating) {
      // 兜底：创建流程若异常中断（未走到 setCreating(false)），到点强制放行，
      // 否则本闸门会让所有会话永久无法建连。
      createTimer = window.setTimeout(() => {
        createTimer = null;
        set((state) => (state.creating ? { creating: false } : state));
      }, CREATE_GATE_MAX_MS);
    }
    set((state) => (state.creating === creating ? state : { creating }));
  },
  clear: () => {
    for (const timer of gateTimers.values()) window.clearTimeout(timer);
    gateTimers.clear();
    if (createTimer !== null) {
      window.clearTimeout(createTimer);
      createTimer = null;
    }
    set((state) =>
      Object.keys(state.pending).length === 0 && !state.creating
        ? state
        : { pending: {}, creating: false },
    );
  },
}));

/**
 * 是否存在「除 excludeSid 之外」的待释放会话 —— 新会话 WS 建连门控。
 * 命令式读取（供非 React 调用点使用；组件内请用 hook selector）。
 */
export function isReleasePending(excludeSid: string | null): boolean {
  const pending = useSessionHandoffStore.getState().pending;
  for (const sid in pending) {
    if (sid !== excludeSid) return true;
  }
  return false;
}
