// 会话释放统一入口 —— 所有「切走即释放」的调用点必须经此函数。
//
// 串行语义（修复「一并发却报超并发」）：deactivate 在后端是耗时操作
// （中断轮次 → 存档 → 归还容器），槽位到响应返回才空出。任何调用点若
// fire-and-forget（如 void deactivate().catch()），新会话的 WS 会在释放
// 落地前建连 → 撞后端并发准入 → QUOTA_EXCEEDED / CAPACITY_FULL。
//
// 流程：①开交接闸门（新会话 WS 暂不建连）②乐观 patch COLD
// ③await deactivate（超时保护）④回查确认服务端已离开 live ⑤关闸门
// 并刷新列表。in-flight Map 按 sid 去重：多处调用点（ModuleWorkspacePage
// 切换 effect、SessionHistory/AppHeader 离开确认弹窗）对同一会话只会
// 发出一次 deactivate。任一步超时/失败也一定关闸（闸门自身另有兜底
// 超时），绝不把新会话永久挡在门外。

import { requestSessionListRefresh } from '../hooks/useSessionList';
import { useSessionHandoffStore } from '../store/sessionHandoffStore';
import { useSessionStore } from '../store/sessionStore';
import { useWsStore } from '../store/wsStore';
import type { SessionStatus } from '../types/session';
import {
  RELEASE_CONFIRM_POLL_INTERVAL_MS,
  RELEASE_CONFIRM_POLL_TIMES,
  RELEASE_CONFIRM_TIMEOUT_MS,
} from '../utils/constants';
import type { SessionProvider } from './types';

/** 释放中的会话 → in-flight promise（同 sid 复用；完成后即移除：会话重新
 *  live 后再切走仍需释放，不能用「已释放过」永久去重）。 */
const releasing = new Map<string, Promise<void>>();

/** 是否已有同会话的释放在进行（调用方判断用）。 */
export function isReleasing(sid: string): boolean {
  return releasing.has(sid);
}

/** 给 Promise 加超时：释放请求不能无限期挂起（后端存档偶发慢）。 */
function withTimeout<T>(promise: Promise<T>, ms: number): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = window.setTimeout(() => reject(new Error('release-timeout')), ms);
    promise.then(
      (value) => {
        window.clearTimeout(timer);
        resolve(value);
      },
      (err: unknown) => {
        window.clearTimeout(timer);
        reject(err);
      },
    );
  });
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

/**
 * 确认中断状态已落地：回查服务端，会话须已离开 live（容器槽位已归还）才
 * 放行新会话建连。deactivate 的 HTTP 响应本身代表 sup.deactivate 已完成，
 * 此处是二次确认（覆盖本地 store 过期、后端异步收敛等导致的状态不一致）。
 * 回查失败（404 / 网络错误）按「已释放」处理 —— 会话不存在即不占槽。
 */
async function confirmReleased(provider: SessionProvider, sid: string): Promise<void> {
  for (let i = 0; i < RELEASE_CONFIRM_POLL_TIMES; i += 1) {
    try {
      const detail = await provider.get(sid);
      if (detail.status !== 'live') {
        useSessionStore.getState().patchSession(sid, { status: detail.status as SessionStatus });
        return;
      }
    } catch {
      return; // 404 / 网络错误：会话已不存在或不可达，按已释放处理
    }
    await sleep(RELEASE_CONFIRM_POLL_INTERVAL_MS);
  }
}

/**
 * 释放会话并确认中断状态落地（返回可 await 的 Promise，幂等）。
 *
 * @param sid 目标会话 id
 * @param provider 当前能力域的 SessionProvider（各调用点均有 agent 引用）
 */
export function releaseSessionWithGate(sid: string, provider: SessionProvider): Promise<void> {
  const inflight = releasing.get(sid);
  if (inflight) return inflight;
  const st = useSessionStore.getState();
  const session = st.sessions[sid];
  // 无需释放（已 cold / 只读 / 会话不存在）：若调用方已预开闸门，立即开闸
  if (!session || session.status !== 'live' || session.read_only) {
    useSessionHandoffStore.getState().end(sid);
    return Promise.resolve();
  }

  // 闸门：释放确认前，其它会话的 WS 不建连（避免撞后端并发准入）
  useSessionHandoffStore.getState().begin(sid);
  // 先归位 WS 状态再乐观标记 COLD：sessionStore 的「状态回退保护」以
  // WS 活动态（ready/connecting）为判据，不归位会让 live→cold 的降级被拦
  useWsStore.getState().setStatus(sid, 'idle');
  // 乐观标记 COLD：列表不闪回 live；后端失败时由会话列表刷新纠正
  st.patchSession(sid, { status: 'cold' });

  const task = (async () => {
    try {
      await withTimeout(provider.deactivate(sid), RELEASE_CONFIRM_TIMEOUT_MS);
      await confirmReleased(provider, sid);
    } catch {
      // deactivate 失败（404/409/超时）说明会话已不在 live 或不可达；
      // 交由后端准入层裁决，闸门已开即不会阻塞新会话太久
    } finally {
      releasing.delete(sid);
      useSessionHandoffStore.getState().end(sid);
      // 会话已释放：连接状态同步归位（避免残留 ready/connecting 造成状态滞后）
      useWsStore.getState().setStatus(sid, 'idle');
      // 释放落地即同步列表：状态圆点（live→cold）不再等下次轮询
      requestSessionListRefresh(useSessionStore.getState().sessions[sid]?.session_type);
    }
  })();
  releasing.set(sid, task);
  return task;
}
