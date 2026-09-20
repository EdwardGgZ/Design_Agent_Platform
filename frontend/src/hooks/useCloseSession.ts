// 删除会话统一入口：确认对话框 → 乐观置 closed → 成功后从 store 彻底移除（后端硬删），
// 失败回滚 + 错误横幅。删除即清理，不再保留只读终态卡片。

import { useCallback, useState } from 'react';
import { closeSession } from '../api/sessions';
import { requestSessionListRefresh } from './useSessionList';
import { useSessionStore } from '../store/sessionStore';
import { useUiStore } from '../store/uiStore';

export interface UseCloseSessionResult {
  /** 待确认关闭的会话 ID（非 null 时渲染 ConfirmDialog）。 */
  pendingSid: string | null;
  /** 请求关闭：打开确认对话框。 */
  requestClose: (sid: string) => void;
  /** 用户确认关闭：执行乐观关闭。 */
  confirmClose: () => void;
  /** 取消关闭。 */
  cancelClose: () => void;
}

/**
 * 删除中的会话（并发去重）：用户连续点几次关闭（或双击确认）时不得重复发
 * DELETE —— 第二次必然 404，会触发无意义的「状态回滚 + 删除会话失败」提示。
 */
const closing = new Set<string>();

/** 乐观置 closed；成功后从 store 移除（后端硬删），失败回滚并提示（导出便于单测）。 */
export async function closeWithRollback(sid: string): Promise<void> {
  if (closing.has(sid)) return;
  closing.add(sid);
  try {
    await closeWithRollbackOnce(sid);
  } finally {
    closing.delete(sid);
  }
}

async function closeWithRollbackOnce(sid: string): Promise<void> {
  const prevStatus = useSessionStore.getState().sessions[sid]?.status;
  const wasCurrent = useSessionStore.getState().currentId === sid;
  // 删除前记录所属能力域，刷新列表时只重拉该域会话
  const sessionType = useSessionStore.getState().sessions[sid]?.session_type;
  useSessionStore.getState().patchSession(sid, { status: 'closed' });
  try {
    await closeSession(sid);
    // 删除成功：从列表与当前会话彻底移除（不再保留只读终态）
    useSessionStore.getState().removeSession(sid);
    if (wasCurrent) useSessionStore.getState().selectSession(null);
    // 刷新触发③：同步服务端权威状态
    requestSessionListRefresh(sessionType);
  } catch {
    // 回滚原状态；全局横幅明确告知失败（client.ts 拦截器可能已按状态码提示，这里兜底覆盖）
    if (prevStatus !== undefined) {
      useSessionStore.getState().patchSession(sid, { status: prevStatus });
    }
    useUiStore.getState().showBanner('error', '删除会话失败，请重试');
  }
}

export function useCloseSession(): UseCloseSessionResult {
  const [pendingSid, setPendingSid] = useState<string | null>(null);

  const requestClose = useCallback((sid: string) => setPendingSid(sid), []);
  const cancelClose = useCallback(() => setPendingSid(null), []);
  // 不在 setState updater 内做副作用：StrictMode 下 updater 会执行两次（避免重复 DELETE）
  const confirmClose = useCallback(() => {
    if (pendingSid) void closeWithRollback(pendingSid);
    setPendingSid(null);
  }, [pendingSid]);

  return { pendingSid, requestClose, confirmClose, cancelClose };
}
