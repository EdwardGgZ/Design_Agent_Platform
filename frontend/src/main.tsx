// 应用入口：StrictMode → App。
// StrictMode 开发态双挂载可提前暴露 effect 清理缺陷（D1）；
// useWebSocket 的 effect 清理会 dispose 旧连接，不会产生双活 WS。
//
// 用户身份初始化（参考 ppt_agent bootstrap）：
// - 内网环境：GuipAPI.xc2.js → globalInfo() / promise.globalInfo() 解析用户信息
// - 外网 / dev 环境：URL 参数 ?User=xxx 获取用户标识
// - localStorage 持久化的 guipUser（refresh 后身份不丢失）
// - 降级默认值 "local-dev"
// - guwpToken 不传递到后端（它不是固定的）

import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
// 全局样式（tailwind + styles/demo.css）必须先于 ./App 求值：
// CSS 后注入者胜（同特异性），而 ./App → router → 各模块就近引入的 index.css
// 需要覆盖 demo.css 里的同名规则。若把本行放到 ./App 之后，模块 CSS 会先注入、
// 反被 demo.css 覆盖（曾导致 modules/home/index.css 的 background-color 失效）。
import './index.css';
import { App } from './App';
import { initGuipUser } from './store/authStore';

// 先获取用户身份（GUIP 实时信息优先，持久化兜底），再挂载 UI，
// 避免首帧即缺用户信息、guipReady 未就绪导致 WS/API 请求缺少身份头。
async function bootstrap(): Promise<void> {
  await initGuipUser();

  const container = document.getElementById('root');
  if (!container) throw new Error('missing #root element');

  createRoot(container).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}

void bootstrap();
