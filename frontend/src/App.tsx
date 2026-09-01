// 顶层应用：平台路由切换（API Key 认证已移除，用户身份由 GUIP SDK 或 URL ?User=xxx 提供）。
// 会话列表拉取下沉到视频模块（useSessionList 在 VideoModulePage 编排）；
// 启动时清除已废弃的 localStorage 会话 ID 缓存（列表服务端权威化）。
// 主题与密度由 useTheme 应用到 <html> 的 data-theme / data-density 属性
//（首屏防闪脚本见 index.html，change: add-frontend-theme-density-a11y）。

import { useEffect } from 'react';
import { LEGACY_SESSION_IDS_KEY } from './utils/constants';
import { AppRouter } from './router';
import { Toaster } from './components/Common/Toaster';
import { useTheme } from './hooks/useTheme';

/** 启动清理：旧版 localStorage 会话 ID 缓存已废弃（列表服务端权威化）。 */
function clearLegacySessionIds(): void {
  try {
    localStorage.removeItem(LEGACY_SESSION_IDS_KEY);
  } catch {
    // ignore
  }
}

export function App() {
  // 挂载后接管主题与密度（首屏属性已由 index.html 内联脚本设置）
  useTheme();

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
