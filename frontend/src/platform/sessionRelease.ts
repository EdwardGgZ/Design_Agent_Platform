// 会话释放统一入口 —— 所有「切走即释放」的调用点必须经此函数。
//
// 严格串行语义（修复「一并发却报超并发」）：deactivate 在后端是耗时操作
// （中断轮次 → 存档 → 归还容器），槽位归还发生在服务端，前端**不能**用
// 「请求已发出 / 已超时」推断它已完成。任何调用点若 fire-and-forget
// （如 void deactivate().catch()），新会话的 WS 会在释放落地前建连 →
// 撞后端并发准入 → QUOTA_EXCEEDED / CAPACITY_FULL。
//
// 流程：①开交接闸门（新会话 WS 暂不建连、创建请求 await 本函数）
// ②乐观 patch COLD ③发 deactivate（仅请求超时保护）④**轮询服务端直到
// 会话自报已离开 live（= 槽位已归还）** ⑤关闸门并刷新列表。
// 放行判据只有第④步的事实，不设"超时即放行"；闸门自身的兜底超时只是
// 防死锁的最后一道保险（正常路径走不到）。
//
// in-flight Map 按 sid 去重：多处调用点（ModuleWorkspacePage 切换 effect、
// SessionHistory/AppHeader 离开确认弹窗、新建会话前置让位）对同一会话只会
// 发出一次 deactivate，而 await 到的是同一个「确认落地」Promise。

import { errorStatus } from '../api/client';
import { requestSessionListRefresh } from '../hooks/useSessionList';
import { useSessionHandoffStore } from '../store/sessionHandoffStore';
import { useSessionStore } from '../store/sessionStore';
import { useWsStore } from '../store/wsStore';
import type { SessionStatus } from '../types/session';
import {
  RELEASE_CONFIRM_MAX_MS,
  RELEASE_CONFIRM_POLL_INTERVAL_MS,
  RELEASE_CONFIRM_POLL_MAX_INTERVAL_MS,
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
 * 确认槽位已归还：轮询服务端，直到会话**自报**已离开 live。
 *
 * 这是严格串行的唯一放行判据 —— 不用「请求已发出 / 已超时」推断。
 * 服务端 `supervisor._evict` 在受保护区里先 `pool.release(sid)`（归还并发
 * 槽位）再 `_persist_status(COLD)`，因此「非 live」成立即代表槽位已归还；
 * 而 DB 尚未更新（仍报 live）时继续等，绝不提前放行。
 *
 * - 404：会话已不存在（不占槽位）→ 确认完成；
 * - 其它错误（网络抖动）：**不足**以判定，继续轮询到预算耗尽；
 * - 预算耗尽仍无定论：按已释放放行并留 console 告警（防死锁，与闸门兜底同源）。
 */
async function confirmReleased(provider: SessionProvider, sid: string): Promise<void> {
  const deadline = Date.now() + RELEASE_CONFIRM_MAX_MS;
  let interval = RELEASE_CONFIRM_POLL_INTERVAL_MS;
  for (;;) {
    try {
      const detail = await provider.get(sid);
      if (detail.status !== 'live') {
        useSessionStore.getState().patchSession(sid, { status: detail.status as SessionStatus });
        return;
      }
    } catch (err) {
      if (errorStatus(err) === 404) return; // 会话不存在即不占槽位
    }
    if (Date.now() >= deadline) {
      console.warn(`[release] ${sid} 释放确认超时（按已释放放行，由后端准入层裁决）`);
      return;
    }
    await sleep(interval);
    interval = Math.min(Math.round(interval * 1.5), RELEASE_CONFIRM_POLL_MAX_INTERVAL_MS);
  }
}

/**
 * 释放会话并确认中断状态落地（返回可 await 的 Promise，幂等）。
 *
 * @param sid 目标会话 id
 * @param provider 当前能力域的 SessionProvider（各调用点均有 agent 引用）
 * @param opts.force 后端已明确告知「该登录仍有会话占着并发槽位」时为 true：
 *   此时不能再按本地 status 过滤 —— 本地可能已被乐观打成 cold（甚至在途
 *   重注水），而槽位实际还被后端持有。强制发一次 deactivate（后端幂等，
 *   已 COLD 返回 409 即视为已释放），是"一并发却撞并发准入"的最后一道自愈。
 */
export function releaseSessionWithGate(
  sid: string,
  provider: SessionProvider,
  opts: { force?: boolean } = {},
): Promise<void> {
  const inflight = releasing.get(sid);
  if (inflight) return inflight;
  const st = useSessionStore.getState();
  const session = st.sessions[sid];
  // 无需释放（已 cold / 只读 / 会话不存在）：若调用方已预开闸门，立即开闸。
  // force 时跳过 status 判定（只读会话与不存在的会话仍然跳过）。
  if (!session || session.read_only || (!opts.force && session.status !== 'live')) {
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
    // ①发 deactivate：仅对**请求本身**做超时保护。超时/失败都**不**视为已释放
    //   （后端可能只是响应慢，容器仍在收尾）—— 是否放行由第②步的服务端确认裁决。
    try {
      await withTimeout(provider.deactivate(sid), RELEASE_CONFIRM_TIMEOUT_MS);
    } catch {
      // 404/409/超时：会话可能已不在 live 或不可达，交给确认轮询判定
    }
    // ②严格串行：轮询到服务端自报已离开 live（槽位已归还）才开闸放行建连。
    try {
      await confirmReleased(provider, sid);
    } catch {
      // 确认过程本身异常（不应发生）：保守按已释放放行，避免把新会话永久挡住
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
