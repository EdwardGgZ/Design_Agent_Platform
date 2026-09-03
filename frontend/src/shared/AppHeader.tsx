// 平台顶栏（依据「饺小创 Dumpling Work」HTML 顶部导航栏视觉）。
// 保留 React 端既有交互（返回 / logo 跳转 / 面包屑），新增「个人空间」按钮。
// 样式从 styles/demo.css 迁出至本文件同级 AppHeader.css，便于维护。

import { useLocation, useNavigate } from 'react-router-dom';
import { getAgentByRoute, stripBasePath } from '../platform/registry';
import { LogoIcon } from './icons';
import './AppHeader.css';

/** 平台级页面（非能力域）的面包屑名。 */
const PLATFORM_PAGE_NAMES: Record<string, string> = {
  '/space': '个人空间',
};

/** 个人空间按钮内嵌 SVG（参考 HTML .library-btn 的图标）。 */
function LibraryIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
      <path d="M20 7H4a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2z" />
      <polyline points="16 21 16 13 8 13 8 21" />
      <line x1="4" y1="7" x2="8" y2="3" />
      <line x1="16" y1="3" x2="20" y2="7" />
    </svg>
  );
}

export function AppHeader() {
  const navigate = useNavigate();
  const { pathname: rawPathname } = useLocation();
  // 剥离 basename（/design_agent）前缀后再做路由判定，避免 basename 只影响匹配、pathname 仍含前缀
  const pathname = stripBasePath(rawPathname);
  const isHome = pathname === '/';
  const moduleName = getAgentByRoute(pathname)?.title ?? PLATFORM_PAGE_NAMES[pathname];

  return (
    <header className="app-header">
      <div className="header-left">
        <button
          type="button"
          className={`header-back${isHome ? '' : ' visible'}`}
          aria-label="返回主页"
          onClick={() => navigate('/')}
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="#2757E0" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M19 12H5M12 19l-7-7 7-7"/>
          </svg>
        </button>

        <div
          className="header-logo"
          onClick={() => navigate('/')}
        >
          <div className="header-logo-icon">
            <LogoIcon />
          </div>
          <div className="header-logo-text">
            <span className="header-logo-name">设计智能体</span>
            <span className="header-logo-ename">Design Agent</span>
          </div>
        </div>
        <div className={`header-title-current${moduleName ? ' visible' : ''}`}>
          <span>|</span>
          <span>{moduleName}</span>
        </div>
      </div>
      <button
        type="button"
        className="header-library-btn"
        aria-label="打开个人空间"
        onClick={() => navigate('/space')}
      >
        <LibraryIcon />
        <span>个人空间</span>
      </button>
    </header>
  );
}