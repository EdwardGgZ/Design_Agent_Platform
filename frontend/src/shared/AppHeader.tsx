// 平台顶栏（demo app-header 1:1）：返回键 / logo / 面包屑。
// 面包屑模块名派生自 AgentRegistry（/space 为平台页，单独映射）。
// 已移除：健康徽标 / 设置入口 / 用户头像（按产品要求不暴露）。

import { useLocation, useNavigate } from 'react-router-dom';
import { getAgentByRoute, stripBasePath } from '../platform/registry';
import { BackIcon, LogoIcon } from './icons';

/** 平台级页面（非能力域）的面包屑名。 */
const PLATFORM_PAGE_NAMES: Record<string, string> = {
  '/space': '个人空间',
};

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
          <BackIcon width={16} height={16} />
        </button>
        <div
          className="header-logo"
          style={{ cursor: 'pointer' }}
          onClick={() => navigate('/')}
        >
          <div className="header-logo-icon">
            <LogoIcon />
          </div>
          设计智能体
        </div>
        <div className={`header-title-current${moduleName ? ' visible' : ''}`}>
          <span>/</span>
          <span>{moduleName}</span>
        </div>
      </div>
    </header>
  );
}
