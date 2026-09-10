// 应用入口：StrictMode → App。
// StrictMode 开发态双挂载可提前暴露 effect 清理缺陷（D1）；
// useWebSocket 的 effect 清理会 dispose 旧连接，不会产生双活 WS。
//
// 用户身份初始化（参考 ppt_agent bootstrap）：
// - 内网环境：GuipAPI.xc2.js → globalInfo() / promise.globalInfo() 解析用户信息
// - 外网 / dev 环境：URL 参数 ?User=xxx 获取用户标识（优先级高于 GUIP）
// - localStorage 持久化的 guipUser（refresh 后身份不丢失）
// - 三者都拿不到 → 无身份，阻断挂载（不再降级 "local-dev" 假身份）
// - guwpToken 不传递到后端（它不是固定的）

import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
// 全局样式（tailwind + styles/demo.css）必须先于 ./App 求值：
// CSS 后注入者胜（同特异性），而 ./App → router → 各模块就近引入的 index.css
// 需要覆盖 demo.css 里的同名规则。若把本行放到 ./App 之后，模块 CSS 会先注入、
// 反被 demo.css 覆盖（曾导致 modules/home/index.css 的 background-color 失效）。
import './index.css';
import { App } from './App';
import { IdentityMissing } from './shared/IdentityMissing';
import { initGuipUser, useAuthStore } from './store/authStore';

// 先获取用户身份（URL ?User= > GUIP 实时 > 本地持久化），再挂载 UI，
// 避免首帧即缺用户信息、guipReady 未就绪导致 WS/API 请求缺少身份头。
async function bootstrap(): Promise<void> {
  await initGuipUser();

  const container = document.getElementById('root');
  if (!container) throw new Error('missing #root element');

  // 无身份：不挂载应用——否则所有请求都缺身份头（后端 401）、且可能以
  // 假身份建会话。改为阻断页 + 一键清理本机身份缓存（换人/串号时兜底）。
  if (!useAuthStore.getState().guipUser?.loginName) {
    createRoot(container).render(<IdentityMissing />);
    return;
  }

  createRoot(container).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}

void bootstrap();
