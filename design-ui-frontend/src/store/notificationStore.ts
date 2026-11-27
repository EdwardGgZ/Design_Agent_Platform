// 公告通知状态：只管理随版本发布的平台更新，生成 / 编辑任务由 taskStore 管理。

import { create } from 'zustand';
import {
  ANNOUNCEMENTS,
  MAX_ANNOUNCEMENTS,
  type Announcement,
} from '../config/announcements';

const STORAGE_KEY = `da.notifications.v1${import.meta.env.BASE_URL}`;

interface PersistedShape {
  readAnnouncementIds: string[];
  clearedBefore: number;
}

const EMPTY: PersistedShape = { readAnnouncementIds: [], clearedBefore: 0 };

function loadPersisted(): PersistedShape {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return { ...EMPTY };
    const data = JSON.parse(raw) as Partial<PersistedShape>;
    return {
      readAnnouncementIds: Array.isArray(data.readAnnouncementIds)
        ? data.readAnnouncementIds.filter((id): id is string => typeof id === 'string')
        : [],
      clearedBefore:
        typeof data.clearedBefore === 'number' && Number.isFinite(data.clearedBefore)
          ? data.clearedBefore
          : 0,
    };
  } catch {
    return { ...EMPTY };
  }
}

function persist(state: PersistedShape): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
  } catch {
    // 隐私模式 / 配额满：公告仍可在当前页面使用
  }
}

interface NotificationState extends PersistedShape {
  markAnnouncementRead: (id: string) => void;
  markAllAnnouncementsRead: () => void;
  clearAnnouncements: () => void;
}

const initial = loadPersisted();

export const useNotificationStore = create<NotificationState>((set, get) => {
  const commit = (patch: Partial<PersistedShape>) => {
    const next = { ...get(), ...patch };
    persist({ readAnnouncementIds: next.readAnnouncementIds, clearedBefore: next.clearedBefore });
    set(patch);
  };

  return {
    ...initial,
    markAnnouncementRead: (id) => {
      if (get().readAnnouncementIds.includes(id)) return;
      commit({ readAnnouncementIds: [...get().readAnnouncementIds, id] });
    },
    markAllAnnouncementsRead: () => {
      const ids = visibleAnnouncements(get().clearedBefore).map((announcement) => announcement.id);
      commit({ readAnnouncementIds: [...new Set([...get().readAnnouncementIds, ...ids])] });
    },
    clearAnnouncements: () => commit({ clearedBefore: Date.now() }),
  };
});

export function visibleAnnouncements(clearedBefore: number): Announcement[] {
  return ANNOUNCEMENTS.filter((announcement) => {
    const at = new Date(announcement.at).getTime();
    return Number.isFinite(at) && at > clearedBefore;
  })
    .sort((a, b) => new Date(b.at).getTime() - new Date(a.at).getTime())
    .slice(0, MAX_ANNOUNCEMENTS);
}

let announcementPopupClaimed = false;

export function claimAnnouncementPopup(): boolean {
  if (announcementPopupClaimed) return false;
  announcementPopupClaimed = true;
  return true;
}
