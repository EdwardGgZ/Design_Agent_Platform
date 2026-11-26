// 通知中心状态：消息通知（产物更新）+ 公告通知（功能更新 / 缺陷修复）。
//
// 两类通知的来源不同：
//   - 公告：`config/announcements.ts` 静态配置，随发版更新；已读按 id 记在本地。
//   - 消息：从 conversationStore 的轮次状态派生 —— 上一刻 turnActive=true、
//     这一刻 false 且最后一条 assistant 消息带产物，就是「刚生成完」。
//     不在轮次内部埋点，避免每个模块各写一遍。
//
// 持久化只存「已读 / 已清空 / 历史消息」三样，弹窗与红点都是运行时状态。
// 存储失败（隐私模式）一律降级为内存态，不阻塞任何主流程。

import { create } from 'zustand';
import {
  ANNOUNCEMENTS,
  MAX_ANNOUNCEMENTS,
  type Announcement,
} from '../config/announcements';
import { useConversationStore } from './conversationStore';
import { useSessionStore } from './sessionStore';

// 存储键带应用前缀：两套前端（/design_agent/ 与 /design_ui/）同源不同 basename，
// 共用键会让 A 应用生成的通知出现在 B 应用里，点过去还跳不到会话。
const STORAGE_KEY = `da.notifications.v1${import.meta.env.BASE_URL}`;

/** 消息通知最多留几条。超出后丢最旧的，新的永远在最前。 */
const MAX_MESSAGES = 10;

/** 产物生成完成的通知项。 */
export interface ArtifactNotice {
  /** `${sid}:${turnIndex}`：同一轮重复到达只留一条 */
  id: string;
  sid: string;
  sessionType: string;
  /** 列表标题，如「对话已完成原型设计」 */
  title: string;
  /** 会话标题（列表副标题） */
  detail: string;
  at: number;
  read: boolean;
  /** 崩溃 / 超时轮次：产物已登记，但这一轮没有正常结束 */
  abnormal?: boolean;
}

/** 产物类型 → 完成文案里的名词。未知类型退回「生成」。 */
const DONE_LABEL: Record<string, string> = {
  'design-taste-frontend': '原型设计',
  'design-taste-frontend-edit': '页面改造',
  hyperframes: '视频',
  'drawio-skill': '图表',
};

interface PersistedShape {
  readAnnouncementIds: string[];
  /** 早于该毫秒时间戳发布的公告视为「已清空」 */
  clearedBefore: number;
  messages: ArtifactNotice[];
}

const EMPTY: PersistedShape = { readAnnouncementIds: [], clearedBefore: 0, messages: [] };

function loadPersisted(): PersistedShape {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return { ...EMPTY };
    const data = JSON.parse(raw) as Partial<PersistedShape>;
    return {
      readAnnouncementIds: Array.isArray(data.readAnnouncementIds)
        ? data.readAnnouncementIds.filter((x): x is string => typeof x === 'string')
        : [],
      clearedBefore:
        typeof data.clearedBefore === 'number' && Number.isFinite(data.clearedBefore)
          ? data.clearedBefore
          : 0,
      messages: Array.isArray(data.messages)
        ? data.messages
            .filter((m): m is ArtifactNotice => !!m && typeof m.id === 'string' && typeof m.sid === 'string')
            .map((m) => ({ ...m, read: !!m.read }))
            // 老版本存过 30 条，读回来先截到当前的 10 条
            .slice(0, MAX_MESSAGES)
        : [],
    };
  } catch {
    return { ...EMPTY };
  }
}

function persist(state: PersistedShape): void {
  try {
    localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({
        readAnnouncementIds: state.readAnnouncementIds,
        clearedBefore: state.clearedBefore,
        // 只留最近 MAX_MESSAGES 条，避免无限增长
        messages: state.messages.slice(0, MAX_MESSAGES),
      }),
    );
  } catch {
    // 隐私模式 / 配额满：通知仍在本页内存里工作，只是刷新后丢
  }
}

interface NotificationState extends PersistedShape {
  /** 生成完成浮层（可点击前往）；null 表示不显示 */
  artifactPopup: ArtifactNotice | null;

  markAnnouncementRead: (id: string) => void;
  markAllAnnouncementsRead: () => void;
  /** 全部清空：发布时刻早于现在的公告不再展示，消息一并清掉 */
  clearAnnouncements: () => void;

  markMessageRead: (id: string) => void;
  markAllMessagesRead: () => void;
  clearMessages: () => void;

  dismissArtifactPopup: () => void;
  /** 内部：轮次收尾时由 watcher 或 turn_error 分支调用 */
  pushArtifactNotice: (input: { sid: string; turnIndex: number; abnormal?: boolean }) => void;
}

const initial = loadPersisted();

export const useNotificationStore = create<NotificationState>((set, get) => {
  /** 变更后落盘并返回新状态（保持所有 action 的落盘点唯一）。 */
  const commit = (patch: Partial<PersistedShape>) => {
    const next = { ...get(), ...patch };
    persist({
      readAnnouncementIds: next.readAnnouncementIds,
      clearedBefore: next.clearedBefore,
      messages: next.messages,
    });
    set(patch);
  };

  return {
    ...initial,
    artifactPopup: null,

    markAnnouncementRead: (id) => {
      const { readAnnouncementIds } = get();
      if (readAnnouncementIds.includes(id)) return;
      commit({ readAnnouncementIds: [...readAnnouncementIds, id] });
    },

    markAllAnnouncementsRead: () => {
      const ids = visibleAnnouncements(get().clearedBefore).map((a) => a.id);
      commit({ readAnnouncementIds: [...new Set([...get().readAnnouncementIds, ...ids])] });
    },

    clearAnnouncements: () => {
      // 以「现在」为界而不是清空已读集合：以后新增的公告仍然会弹出。
      // 只清公告，不动消息 —— 面板的「全部清空」按当前 tab 生效。
      commit({ clearedBefore: Date.now() });
    },

    markMessageRead: (id) => {
      commit({ messages: get().messages.map((m) => (m.id === id ? { ...m, read: true } : m)) });
    },

    markAllMessagesRead: () => {
      commit({ messages: get().messages.map((m) => (m.read ? m : { ...m, read: true })) });
    },

    clearMessages: () => {
      commit({ messages: [] });
      set({ artifactPopup: null });
    },

    dismissArtifactPopup: () => set({ artifactPopup: null }),

    pushArtifactNotice: ({ sid, turnIndex, abnormal = false }) => {
      const id = `${sid}:${turnIndex}`;
      const { messages } = get();
      const existing = messages.find((m) => m.id === id);
      // 同一轮只留一条。唯一例外是把「已完成」升级成「异常」：正常通知可能先于
      // 失败判定到达（取决于收尾时序），升级后重弹一次，免得用户看到「已完成」
      // 却点开一个半成品。反向不降级 —— 已经确认崩过就是崩过。
      if (existing && (!abnormal || existing.abnormal)) return;
      const summary = useSessionStore.getState().sessions[sid];
      const sessionType = summary?.session_type ?? '';
      const label = DONE_LABEL[sessionType] ?? '生成';
      const notice: ArtifactNotice = {
        id,
        sid,
        sessionType,
        title: abnormal ? `${label}异常结束，已保留产物` : `对话已完成${label}`,
        detail: summary?.title ?? '',
        at: Date.now(),
        read: false,
        abnormal,
      };
      commit({
        messages: [notice, ...messages.filter((m) => m.id !== id)].slice(0, MAX_MESSAGES),
      });
      set({ artifactPopup: notice });
    },
  };
});

/**
 * 当前可见的公告：按发布时间倒序，剔除用户清空过的旧公告，最多留最近 5 条。
 *
 * 截断放在这里而不是组件里，面板列表、未读数、「一键已读」三处用的是同一份结果，
 * 三处口径不会打架。
 */
export function visibleAnnouncements(clearedBefore: number): Announcement[] {
  return ANNOUNCEMENTS.filter((a) => {
    const at = new Date(a.at).getTime();
    return Number.isFinite(at) && at > clearedBefore;
  })
    .sort((a, b) => new Date(b.at).getTime() - new Date(a.at).getTime())
    .slice(0, MAX_ANNOUNCEMENTS);
}

let watcherStarted = false;

/**
 * 启动产物完成监听（全局只启一次）。
 *
 * 判据：某会话 turnActive 由 true → false，且最后一条 assistant 消息已停止流式、
 * 带 hasArtifact。失败轮次（无产物）不通知 —— 错误已有聊天内的失败提示，
 * 再弹一条只会让用户以为成功了。
 *
 * 崩溃轮次不走这里：turn_error 先置 turnActive=false、之后才标产物，按上面的
 * 判据永远抓不到，由 useWebSocket 的 turn_error 分支直接补发 abnormal 通知。
 */
export function startNotificationWatcher(): void {
  if (watcherStarted) return;
  watcherStarted = true;
  useConversationStore.subscribe((state, prev) => {
    for (const [sid, conv] of Object.entries(state.conversations)) {
      const wasActive = prev.conversations[sid]?.turnActive ?? false;
      if (!wasActive || conv.turnActive) continue;
      const last = [...conv.messages]
        .reverse()
        .find((m) => m.kind === 'assistant' && !m.streaming);
      if (!last || last.kind !== 'assistant' || !last.hasArtifact) continue;
      useNotificationStore.getState().pushArtifactNotice({ sid, turnIndex: last.turnIndex });
    }
  });
}
