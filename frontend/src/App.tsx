// 顶层应用：平台路由切换（API Key 认证已移除，用户身份由 GUIP SDK 或 URL ?User=xxx 提供）。
// 会话列表拉取下沉到视频模块（useSessionList 在 VideoModulePage 编排）；
// 启动时清除已废弃的 localStorage 会话 ID 缓存（列表服务端权威化）。

import { useEffect } from 'react';
import { LEGACY_SESSION_IDS_KEY } from './utils/constants';
import { AppRouter } from './router';
import { Toaster } from './components/Common/Toaster';

/** 启动清理：旧版 localStorage 会话 ID 缓存已废弃（列表服务端权威化）。 */
function clearLegacySessionIds(): void {
  try {
    localStorage.removeItem(LEGACY_SESSION_IDS_KEY);
  } catch {
    // ignore
  }
}

export function App() {
  useEffect(() => {
    clearLegacySessionIds();
  }, []);

  return (
    <>
      <AppRouter />
      <Toaster />
    </>
  );
}
