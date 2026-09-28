// 重命名会话统一入口：输入对话框 → 乐观写入新标题 → 成功后以服务端返回校正，
// 失败回滚原标题 + 错误横幅。
//
// 与删除（useCloseSession）的区别：重命名是**纯元数据更新**（不释放容器、不建
// WS、不改生命周期），故不做「会话是否 live」限制 —— 只读（已关闭 / 已删除）
// 会话同样可改名，否则历史存档列表无法整理。

import { useCallback, useState } from 'react';
import { renameSession } from '../api/sessions';
import { useSessionStore } from '../store/sessionStore';
import { useUiStore } from '../store/uiStore';

/** 标题长度上限（与后端 SessionRenameRequest.title 的 max_length 一致）。 */
export const SESSION_TITLE_MAX_LEN = 100;

/**
 * 重命名中的会话（并发去重）：连续提交（或双击保存）时不得重复发 PATCH，
 * 否则后发的响应可能覆盖先发结果，且失败时回滚到已被覆盖的「原」标题。
 */
const renaming = new Set<string>();

export interface UseRenameSessionResult {
  /** 待重命名的会话 ID（非 null 时渲染重命名对话框）。 */
  pendingSid: string | null;
  /** 请求重命名：打开输入对话框。 */
  requestRename: (sid: string) => void;
  /** 用户确认：提交新标题。 */
  confirmRename: (title: string) => void;
  /** 取消重命名。 */
  cancelRename: () => void;
}

/**
 * 乐观写入新标题；成功后以服务端返回值校正，失败回滚并提示（导出便于单测）。
 *
 * 返回是否成功提交（会话已不存在 / 正在重命名中 → false，不弹失败横幅）。
 */
export async function renameWithRollback(sid: string, title: string): Promise<boolean> {
  const trimmed = title.trim();
  if (renaming.has(sid)) return false;
  const store = useSessionStore.getState();
  const existing = store.sessions[sid];
  if (!existing) return false; // 会话已不在本地列表（如已删除）：无需提示
  const prevTitle = existing.title;
  renaming.add(sid);
  // 乐观写入：空串 = 清除自定义标题（后端回退首轮 prompt，前端展示层同理）
  store.patchSession(sid, { title: trimmed || null });
  try {
    const updated = await renameSession(sid, trimmed);
    // 以服务端落库结果为准（防御后端截断 / 规范化造成的显示漂移）
    useSessionStore.getState().patchSession(sid, { title: updated.title ?? null });
    return true;
  } catch {
    useSessionStore.getState().patchSession(sid, { title: prevTitle ?? null });
    useUiStore.getState().showBanner('error', '重命名会话失败，请重试');
    return false;
  } finally {
    renaming.delete(sid);
  }
}

export function useRenameSession(): UseRenameSessionResult {
  const [pendingSid, setPendingSid] = useState<string | null>(null);

  const requestRename = useCallback((sid: string) => setPendingSid(sid), []);
  const cancelRename = useCallback(() => setPendingSid(null), []);
  // 不在 setState updater 内做副作用：StrictMode 下 updater 会执行两次（避免重复 PATCH）
  const confirmRename = useCallback(
    (title: string) => {
      if (pendingSid) void renameWithRollback(pendingSid, title);
      setPendingSid(null);
    },
    [pendingSid],
  );

  return { pendingSid, requestRename, confirmRename, cancelRename };
}
