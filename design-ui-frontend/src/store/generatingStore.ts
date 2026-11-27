// 跨页签 / 跨设备的「正在生成」状态。
//
// 本地轮次的 turnActive 只存在于发起它的那个页签内存里，换个页签看就是「没人在跑」，
// 红点也就失去了提示意义。这里改为轮询后端：本登录名下有哪些 live 生成会话，
// 于是同一账号在另一个页签、另一台设备发起的轮次，本页签同样能看到呼吸红点。
//
// 只读、不持久化：它描述的是「此刻」，刷新页面或断网后由下一次轮询重建。

import { create } from 'zustand';
import { listGeneratingSessions, type SessionOccupant } from '../api/sessions';

/** 轮询间隔。一次请求最多查一次库（无生成时不查），成本可忽略。 */
const POLL_MS = 10_000;

interface GeneratingState {
  /** 本登录名下正在生成的会话（含其他页签 / 其他设备发起的）。 */
  items: SessionOccupant[];
  refresh: () => Promise<void>;
}

export const useGeneratingStore = create<GeneratingState>((set) => ({
  items: [],
  refresh: async () => {
    try {
      set({ items: await listGeneratingSessions() });
    } catch {
      // 失败保留上一次结果：网络抖动时红点不该闪断，也不该误报「已结束」
    }
  },
}));

let watcherStarted = false;

/**
 * 启动轮询（全局只启一次）。
 *
 * 页签隐藏时暂停：看不见的页面不需要红点，也省掉后台请求；重新可见时立刻补一次，
 * 避免切回来的头 10 秒里状态是旧的。
 */
export function startGeneratingWatcher(): void {
  if (watcherStarted) return;
  watcherStarted = true;

  const { refresh } = useGeneratingStore.getState();
  void refresh();

  setInterval(() => {
    if (document.visibilityState === 'visible') void refresh();
  }, POLL_MS);

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') void refresh();
  });
}
