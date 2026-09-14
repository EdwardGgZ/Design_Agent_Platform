// 会话列表编排（F1.2/F1.3）：服务端权威列表拉取/分页/事件驱动刷新。
// 四个刷新触发：①guipReady 就绪 ②创建成功 ③关闭成功
// ④session_ready（让位可视化）⑤window focus（≥10s 节流）；手动刷新兜底，不做后台轮询（Q3）。
// 动作为模块级函数（Sidebar 桌面/移动端双实例共用），useSessionList 只挂载触发器。
// API Key 认证已移除——用户身份由 GUIP SDK 或 URL ?User=xxx 提供。

import { useEffect, useRef } from 'react';
import { errorStatus } from '../api/client';
import { listSessions } from '../api/sessions';
import { useAuthStore } from '../store/authStore';
import { useSessionHandoffStore } from '../store/sessionHandoffStore';
import { useSessionStore } from '../store/sessionStore';
import { useUiStore } from '../store/uiStore';
import type { SessionSummary } from '../types/api';

const PAGE_SIZE = 20;
/** window focus 刷新节流间隔。 */
const FOCUS_REFRESH_THROTTLE_MS = 10_000;

/**
 * 刷新序号：只认最后一次请求的结果。
 * 切换会话 / 释放确认 / session_ready 会连续触发刷新，旧响应后到会把列表
 * 状态回退（例如刚释放的会话被旧响应改回 live → 绿标闪回），故过期响应
 * 一律丢弃。
 */
let refreshSeq = 0;

/**
 * 正在释放中的会话不采纳服务端 status：刷新请求可能在 deactivate 之前发出，
 * 其响应里的 live 会把本地已确认的 COLD 覆盖回去（绿标闪回）。
 * status 置 undefined —— mergeSession 为 patch 语义，跳过该字段保留本地值。
 */
function maskReleasingStatus(items: SessionSummary[]): SessionSummary[] {
  const pending = useSessionHandoffStore.getState().pending;
  if (Object.keys(pending).length === 0) return items;
  return items.map((item) =>
    item.session_id in pending ? { ...item, status: undefined } : item,
  ) as SessionSummary[];
}

/** 刷新会话列表（重置到第一页，保序合并已加载页）；sessionType 仅拉取本能力域会话。 */
export async function refreshSessionList(sessionType?: string): Promise<void> {
  const seq = (refreshSeq += 1);
  const store = useSessionStore.getState();
  if (store.order.length === 0) store.setLoading(true);
  try {
    const resp = await listSessions({ limit: PAGE_SIZE, offset: 0, session_type: sessionType });
    if (seq !== refreshSeq) return; // 已有更新的刷新在飞：丢弃本次结果
    useSessionStore.getState().applyListPage(
      // 正在释放中的会话：不接受服务端 status（请求在释放前发出时仍是 live），
      // 保留本地已确认的 COLD，避免绿标闪回。
      maskReleasingStatus(resp.items),
      { total: resp.total, offset: 0 },
      'replace',
    );
  } catch (err) {
    if (seq !== refreshSeq) return;
    const status = errorStatus(err);
    if (status === 404 || status === 405) {
      // 旧后端未部署列表接口：降级空列表 + banner，不回退 localStorage 方案
      useUiStore
        .getState()
        .showBanner('warning', '后端版本过旧，暂不支持会话列表，请升级 session-service');
    } else {
      useUiStore.getState().showBanner('error', '获取会话列表失败，请稍后重试');
    }
  } finally {
    if (seq === refreshSeq) useSessionStore.getState().setLoading(false);
  }
}

/** 加载下一页（offset 递增追加）；sessionType 需与首屏刷新保持一致。 */
export async function loadMoreSessions(sessionType?: string): Promise<void> {
  const { offset, hasMore, loadingMore, setLoadingMore } = useSessionStore.getState();
  if (!hasMore || loadingMore) return;
  // 快照当前刷新序号：期间若发生 refreshSessionList（replace），本次分页用的
  // 是过期 offset，必须丢弃 —— 否则 applyListPage 会以旧 offset 重算
  // offset/hasMore，并把可能已不在第一页的会话追加进 order。
  const seq = refreshSeq;
  setLoadingMore(true);
  try {
    const resp = await listSessions({ limit: PAGE_SIZE, offset, session_type: sessionType });
    if (seq !== refreshSeq) return;
    useSessionStore
      .getState()
      .applyListPage(resp.items, { total: resp.total, offset }, 'append');
  } catch {
    useUiStore.getState().showBanner('error', '加载更多会话失败，请重试');
  } finally {
    useSessionStore.getState().setLoadingMore(false);
  }
}

/** 请求刷新会话列表（创建成功/关闭成功/session_ready 处调用）；sessionType 过滤能力域。 */
export function requestSessionListRefresh(sessionType?: string): void {
  void refreshSessionList(sessionType);
}

/** 挂载列表刷新触发器（模块工作台调用）：guipReady 就绪 + 能力域切换 + window focus 节流。 */
export function useSessionList(sessionType?: string): void {
  const guipReady = useAuthStore((s) => s.guipReady);
  const lastFocusRefreshAt = useRef(0);

  // 触发①：GUIP 用户身份就绪 / 能力域切换（/ui → /drawio 时按新域重拉）
  useEffect(() => {
    if (guipReady) void refreshSessionList(sessionType);
  }, [guipReady, sessionType]);

  // 触发⑤：window focus（≥10s 节流）
  useEffect(() => {
    const onFocus = () => {
      const now = Date.now();
      if (now - lastFocusRefreshAt.current < FOCUS_REFRESH_THROTTLE_MS) return;
      lastFocusRefreshAt.current = now;
      void refreshSessionList(sessionType);
    };
    window.addEventListener('focus', onFocus);
    return () => window.removeEventListener('focus', onFocus);
  }, [sessionType]);
}
