// 路由表（ design-agent-platform）：能力域路由派生自 AgentRegistry，
// 平台级页面（主页 / 个人空间）单独声明。布局层承载 AppHeader + 错误横幅。
//
// 三层入口：卡片页 "/" → 双专区首页 "/hub" → 能力域工作台 "/ui"。
// "/hub" 自带导航，故渲染在 PlatformLayout 之外（进来会叠出两条导航条）。

import { Suspense, lazy } from 'react';
import { BrowserRouter, Outlet, Route, Routes } from 'react-router-dom';
import { ErrorBanner } from './components/Common/ErrorBanner';
import { HomePage } from './modules/home/HomePage';
import { HubPage } from './modules/hub/HubPage';
import { listAgents } from './platform/registry';
import { AppHeader } from './shared/AppHeader';

const SpacePage = lazy(() =>
  import('./modules/space/SpacePage').then((m) => ({ default: m.SpacePage })),
);

function PageFallback() {
  return (
    <div className="flex flex-1 items-center justify-center text-muted min-h-[240px]">
      加载中…
    </div>
  );
}

function PlatformLayout() {
  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        height: '100%',
        minHeight: 0,
        overflow: 'hidden',
      }}
    >
      <AppHeader />
      <ErrorBanner />
      {/* 内容区：占据 header 之下全部空间；超出时在内容区滚动（滚动条出现在最右侧）。
       * workspace 页 page-detail 是 height: 100%，不会撑高本容器，所以工作台页面无滚动；
   * homepage 等内容可能更高的页面，超出后滚动条在本容器最右侧出现。 */}
      <div
        className="platform-content"
        style={{
          flex: 1,
          minHeight: 0,
          display: 'flex',
          flexDirection: 'column',
          backgroundColor: '#F7F5F0',
          overflowY: 'auto',
          overflowX: 'hidden',
        }}
      >
        <Suspense fallback={<PageFallback />}>
          <Outlet />
        </Suspense>
      </div>
    </div>
  );
}

export function AppRouter() {
  return (
    // basename 对齐网关入口前缀（vite base=/design_agent/）。
    // 必须保留结尾斜杠（/design_agent/）：网关 location /design_agent/
    // 仅匹配带尾斜杠的路径，若 basename 为裸 /design_agent，则 navigate('/')
    // 生成的 URL 为 /design_agent（无尾斜杠），网关不匹配 → 白屏；刷新
    // 也会丢端口/前缀。保留尾部 / 后所有站内 URL 统一为 /design_agent/...。
    <BrowserRouter basename={import.meta.env.BASE_URL}>
      <Routes>
        {/* 双专区首页：卡片页点「网页原型界面生成助手」落到这里，点「原型生成」进 /ui */}
        <Route path="/hub" element={<HubPage />} />
        <Route element={<PlatformLayout />}>
          <Route path="/" element={<HomePage />} />
          {/* 能力域路由：注册表派生，新增能力域零路由改动 */}
          {listAgents().map((agent) => (
            <Route key={agent.id} path={agent.route}>
              <Route index element={<agent.page />} />
              {/* 会话详情 URL（如 /video/{sid}）复用同一页面；sid 由 sessionStore 持有 */}
              <Route path=":sid" element={<agent.page />} />
            </Route>
          ))}
          <Route path="/space" element={<SpacePage />} />
          <Route path="*" element={<HomePage />} />
        </Route>
      </Routes>
    </BrowserRouter>
  );
}
