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

import { errorStatus, extractErrorCode } from '../api/client';
import { requestSessionListRefresh } from '../hooks/useSessionList';
import { useConversationStore } from '../store/conversationStore';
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
 * @param opts.force 显式授权「中断生成中的轮次」并为 true 时跳过本地 status 过滤。
 *   两个来源会置 force：
 *   ① 本页确认弹窗/新建让位中本页 currentId 的会话（用户主动切走自己会话）；
 *   ② 后端已告知槽位被占的重领自愈（本地被打 cold / 在途重注水）。
 *   未置 force 时，若本页并未驱动该会话的生成（另一标签页在跑），后端对
 *   生成中的会话返回 409 —— 本函数不强杀，直接开闸并回正乐观 cold。
 *
 * 「本页是否正在驱动生成」= conversationStore.turnActive(sid)，仅当本 tab 收到
 * 该会话的生成帧时为 true；多标签页下这是区分「自己生成」与「他页生成」的最准信号。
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

  // 后端是否授权中断生成中的轮次：显式 force，或本页自己正在驱动该会话。
  const backendForce =
    opts.force === true ||
    (useConversationStore.getState().conversations[sid]?.turnActive ?? false);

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
    //   例外：409 且 code=session_generating = 本页无权中断他页正在生成的轮次，
    //   根本没释放 → 把乐观 cold 回正 live，立即开闸不进确认轮询。其余 409
    //   （如「会话未活跃」= 后端已 COLD）/ 404 / 超时：交给确认轮询按服务端事实收敛。
    let generatingRefused = false;
    try {
      await withTimeout(provider.deactivate(sid, { force: backendForce }), RELEASE_CONFIRM_TIMEOUT_MS);
    } catch (err) {
      if (
        errorStatus(err) === 409 &&
        (await extractErrorCode(err)) === 'session_generating'
      ) {
        generatingRefused = true;
      }
      // 其它错误（含「会话未活跃」409 / 404 / 超时 / 网络抖动）：交给确认轮询判定
    }
    if (generatingRefused) {
      // 本 tab 无权中断（他页生成中）：乐观 cold 属误标，回正。
      useSessionStore.getState().patchSession(sid, { status: 'live' });
    } else {
      // ②严格串行：轮询到服务端自报已离开 live（槽位已归还）才开闸放行建连。
      try {
        await confirmReleased(provider, sid);
      } catch {
        // 确认过程本身异常（不应发生）：保守按已释放放行，避免把新会话永久挡住
      }
    }
    releasing.delete(sid);
    useSessionHandoffStore.getState().end(sid);
    // 会话已释放 / 本 tab 已不再驱动：连接状态同步归位
    useWsStore.getState().setStatus(sid, 'idle');
    // 释放落地（或被拒回正）即同步列表：状态圆点不再等下次轮询
    requestSessionListRefresh(useSessionStore.getState().sessions[sid]?.session_type);
  })();
  releasing.set(sid, task);
  return task;
}

/**
 * 释放「本模块列表看不到」的跨模块占用者（预检命中的其他模块生成中会话）。
 *
 * 不能走 releaseSessionWithGate：它先查本模块 store，占用者不在列表里会被
 * 「session 缺失」短路跳过 deactivate。本函数不依赖 store 存在性：
 * ①开闸门（目标 WS 等它释放完再建连）→ ②deactivate(force)（REST 按 sid +
 * login 归属，跨模块可达）→ ③轮询确认非 live（槽位已归还）→ ④开闸。
 * 列表刷新按**调用方模块**（refreshSessionType），绝不用占用者的 session_type
 *（否则会把别的域会话灌进本模块列表，串味）。
 */
export function releaseExternalOccupant(
  sid: string,
  provider: SessionProvider,
  opts: { refreshSessionType?: string } = {},
): Promise<void> {
  const inflight = releasing.get(sid);
  if (inflight) return inflight;
  useSessionHandoffStore.getState().begin(sid);
  useWsStore.getState().setStatus(sid, 'idle');
  const task = (async () => {
    try {
      await withTimeout(provider.deactivate(sid, { force: true }), RELEASE_CONFIRM_TIMEOUT_MS);
    } catch {
      // deactivate 失败/超时不视为已释放，是否放行由确认轮询按服务端事实裁决
    }
    try {
      await confirmReleased(provider, sid);
    } catch {
      // 确认异常：保守放行，避免把目标会话永久挡在门外
    }
    releasing.delete(sid);
    useSessionHandoffStore.getState().end(sid);
    useWsStore.getState().setStatus(sid, 'idle');
    if (opts.refreshSessionType) requestSessionListRefresh(opts.refreshSessionType);
  })();
  releasing.set(sid, task);
  return task;
}
