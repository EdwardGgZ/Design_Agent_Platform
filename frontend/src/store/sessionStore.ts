// 会话列表状态：服务端权威列表（GET /v1/sessions 分页）+ summary ∪ detail 合并模型。
// merge 为 patch 语义（新数据字段覆盖、未返回字段保留），杜绝 summary 刷新
// 冲掉 permission_policy 等 detail 独有字段（F1.1）；sessionStorage 只持久化
// 选中项（F1.7）—— 与身份同生命周期：刷新保留，关页即清（换人后不会自动
// 选中上一用户的会话）。

import { create } from 'zustand';
import type { SessionSummary } from '../types/api';
import type { Session } from '../types/session';
import { STORAGE_KEYS } from '../utils/constants';
import { useConversationStore } from './conversationStore';
import { useWsStore } from './wsStore';

interface SessionState {
  /** session_id -> Session（summary ∪ detail 合并实体） */
  sessions: Record<string, Session>;
  /** 展示顺序（服务端 created_at 倒序 + 本地新建在前）。 */
  order: string[];
  currentId: string | null;
  /** 列表首屏拉取进行中。 */
  loading: boolean;
  /** 加载更多（下一页）进行中。 */
  loadingMore: boolean;
  /** 服务端过滤条件下的总条数（分页用）。 */
  total: number;
  /** 已加载条数（下一页 offset）。 */
  offset: number;
  hasMore: boolean;
  addSession: (session: Session) => void;
  /** patch 合并单个会话（新字段覆盖、未返回字段保留）；不存在则追加。 */
  updateSession: (session: Session) => void;
  patchSession: (sid: string, patch: Partial<Session>) => void;
  /**
   * 应用列表分页响应（F1.2）：
   * - replace（刷新/首屏）：第一页顺序为准，已加载的其余会话保序拼后；
   * - append（加载更多）：新增 ID 追加到尾部保序。
   */
  applyListPage: (
    items: SessionSummary[],
    meta: { total: number; offset: number },
    mode: 'replace' | 'append',
  ) => void;
  /** 仅限会话已不存在（4404）场景：移除并级联清理对话/WS 状态。 */
  removeSession: (sid: string) => void;
  selectSession: (sid: string | null) => void;
  setLoading: (loading: boolean) => void;
  setLoadingMore: (loading: boolean) => void;
  /** 清空全部（清除 API Key 时用）。 */
  reset: () => void;
}

/** 启动时恢复本标签页持久化的选中会话 ID（F1.7；关页即清，见模块头注释）。 */
export function loadPersistedCurrentId(): string | null {
  try {
    return sessionStorage.getItem(STORAGE_KEYS.currentSessionId);
  } catch {
    return null;
  }
}

function persistCurrentId(sid: string | null): void {
  try {
    if (sid) sessionStorage.setItem(STORAGE_KEYS.currentSessionId, sid);
    else sessionStorage.removeItem(STORAGE_KEYS.currentSessionId);
  } catch {
    // ignore
  }
}

/** patch 合并：undefined 字段不覆盖已有值（summary 刷新不丢 detail 字段）。 */
function mergeSession(existing: Session | undefined, incoming: Partial<Session>): Session {
  const base: Record<string, unknown> = { ...(existing ?? {}) };
  for (const [key, value] of Object.entries(incoming)) {
    if (value !== undefined) base[key] = value;
  }
  return base as unknown as Session;
}

/**
 * 状态回退保护（绿标防打回）：会话已在本地标记 live 且其 WS 通道仍处于
 * 活动态（ready/connecting）时，不接受过期快照（列表 / 详情请求发出时
 * 后端尚未完成恢复）携带的 cold/creating 覆盖 —— 否则恢复完成瞬间的绿标
 * 会被迟到的响应打回灰点，且没有触发器再刷新，直到下一次手动刷新。
 *
 * 主动释放路径不受影响：releaseSessionWithGate 在乐观 patch COLD 前已把
 * 该会话的 WS 状态归位 idle（不在保护集内）。降级判定只拦 status 字段，
 * 其余字段（turn_count / title 等）正常合并。
 */
function statusDowngradeBlocked(
  sid: string,
  existing: Session | undefined,
  incomingStatus: string | undefined,
): boolean {
  if (!incomingStatus || incomingStatus === 'live') return false;
  if (existing?.status !== 'live') return false;
  const ws = useWsStore.getState().status[sid];
  return ws === 'ready' || ws === 'connecting';
}

export const useSessionStore = create<SessionState>((set) => ({
  sessions: {},
  order: [],
  currentId: null,
  loading: false,
  loadingMore: false,
  total: 0,
  offset: 0,
  hasMore: false,
  addSession: (session) =>
    set((state) => {
      const sid = session.session_id;
      return {
        sessions: { ...state.sessions, [sid]: mergeSession(state.sessions[sid], session) },
        order: [sid, ...state.order.filter((id) => id !== sid)],
      };
    }),
  updateSession: (session) =>
    set((state) => {
      const sid = session.session_id;
      const existing = state.sessions[sid];
      const safe = statusDowngradeBlocked(sid, existing, session.status)
        ? { ...session, status: existing!.status }
        : session;
      const sessions = {
        ...state.sessions,
        [sid]: mergeSession(existing, safe),
      };
      if (!state.order.includes(sid)) {
        return { sessions, order: [...state.order, sid] };
      }
      return { sessions };
    }),
  patchSession: (sid, patch) =>
    set((state) => {
      const existing = state.sessions[sid];
      if (!existing) return state;
      const safe = statusDowngradeBlocked(sid, existing, patch.status)
        ? { ...patch, status: undefined }
        : patch;
      return { sessions: { ...state.sessions, [sid]: mergeSession(existing, safe) } };
    }),
  applyListPage: (items, meta, mode) =>
    set((state) => {
      const pageIds = items.map((s) => s.session_id);
      if (mode === 'replace') {
        // 服务端第一页为唯一真相（F1.2+）：replace 时只保留当前页 + 正在查看的
        // 会话，避免跨模块切换后旧模块会话残留进其他模块列表（“会话串”）。
        const sessions: Record<string, Session> = {};
        for (const summary of items) {
          const existing = state.sessions[summary.session_id];
          // 状态回退保护：本地 live + WS 活动中的会话不接受过期快照降级
          const safe = statusDowngradeBlocked(summary.session_id, existing, summary.status)
            ? { ...summary, status: existing!.status }
            : summary;
          sessions[summary.session_id] = mergeSession(existing, safe);
        }
        // 乐观占位（新建中）不来自服务端：保留至创建落地/失败移除，置顶展示
        const optimisticIds = Object.keys(state.sessions).filter(
          (id) => state.sessions[id]?.optimistic,
        );
        for (const id of optimisticIds) {
          if (!(id in sessions)) sessions[id] = state.sessions[id];
        }
        // 正在查看的会话若不在第一页（历史较久），保留其 map 条目避免工作台
        // 丢活会话；同时追加到列表尾部，保证侧栏仍可选中它。
        let order = [...optimisticIds, ...pageIds];
        if (
          state.currentId &&
          !pageIds.includes(state.currentId) &&
          state.sessions[state.currentId]
        ) {
          sessions[state.currentId] = state.sessions[state.currentId];
          order = [...pageIds, state.currentId];
        }
        const offset = items.length;
        return {
          sessions,
          order,
          total: meta.total,
          offset,
          hasMore: offset < meta.total,
        };
      }
      const sessions = { ...state.sessions };
      for (const summary of items) {
        const existing = sessions[summary.session_id];
        const safe = statusDowngradeBlocked(summary.session_id, existing, summary.status)
          ? { ...summary, status: existing!.status }
          : summary;
        sessions[summary.session_id] = mergeSession(existing, safe);
      }
      const order = [...state.order, ...pageIds.filter((id) => !state.order.includes(id))];
      const offset = meta.offset + items.length;
      return {
        sessions,
        order,
        total: meta.total,
        offset,
        hasMore: offset < meta.total,
      };
    }),
  removeSession: (sid) => {
    set((state) => {
      const sessions = { ...state.sessions };
      delete sessions[sid];
      const currentId = state.currentId === sid ? null : state.currentId;
      if (currentId !== state.currentId) persistCurrentId(currentId);
      return {
        sessions,
        order: state.order.filter((id) => id !== sid),
        currentId,
      };
    });
    // 级联清理对话与 WS 残留状态，避免删除后内存泄漏（A9）
    useConversationStore.getState().removeConversation(sid);
    useWsStore.getState().clear(sid);
  },
  selectSession: (sid) => {
    persistCurrentId(sid);
    set({ currentId: sid });
  },
  setLoading: (loading) => set({ loading }),
  setLoadingMore: (loadingMore) => set({ loadingMore }),
  reset: () => {
    persistCurrentId(null);
    set({
      sessions: {},
      order: [],
      currentId: null,
      loading: false,
      loadingMore: false,
      total: 0,
      offset: 0,
      hasMore: false,
    });
  },
}));
