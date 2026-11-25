// 路由表（ design-agent-platform）：能力域路由派生自 AgentRegistry，
// 平台级页面（个人空间）单独声明。布局层承载 AppHeader + 错误横幅。
//
// 本工程是**单能力域的独立应用**（见 platform/registry.tsx）：
// - `/` 是双专区首页（原型生成 / 原型编辑），也是进入本应用的落地页；
// - `/ui` 是唯一能力域的工作台，首页点「原型生成」进入；
// - 未知路径回首页，不再直接落工作台（否则首页永远无法作为默认入口）。
// 首页自带导航，因此不套 PlatformLayout（那会多出一条 AppHeader）。

import { Suspense, lazy } from 'react';
import { BrowserRouter, Navigate, Outlet, Route, Routes } from 'react-router-dom';
import { ErrorBanner } from './components/Common/ErrorBanner';
import { HomePage } from './modules/home/HomePage';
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
    // basename 对齐网关入口前缀（vite base=/ui_agent/）。
    // 必须保留结尾斜杠（/ui_agent/）：网关 location /ui_agent/
    // 仅匹配带尾斜杠的路径，若 basename 为裸 /design_ui，则 navigate('/')
    // 生成的 URL 为 /design_ui（无尾斜杠），网关不匹配 → 白屏；刷新
    // 也会丢端口/前缀。保留尾部 / 后所有站内 URL 统一为 /ui_agent/...。
    <BrowserRouter basename={import.meta.env.BASE_URL}>
      <Routes>
        {/* 首页：自带导航（logo + 原型生成/原型编辑 + 个人空间 + 消息通知），
            渲染在 PlatformLayout 之外，避免与 AppHeader 叠成两条导航。 */}
        <Route path="/" element={<HomePage />} />
        <Route element={<PlatformLayout />}>
          {/* 能力域路由：注册表派生，新增能力域零路由改动 */}
          {listAgents().map((agent) => (
            <Route key={agent.id} path={agent.route}>
              <Route index element={<agent.page />} />
              {/* 会话详情 URL（如 /ui/{sid}）复用同一页面；sid 由 sessionStore 持有 */}
              <Route path=":sid" element={<agent.page />} />
            </Route>
          ))}
          <Route path="/space" element={<SpacePage />} />
        </Route>
        {/* 未知路径回首页（含旧书签里的 /index 之类） */}
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  );
}
