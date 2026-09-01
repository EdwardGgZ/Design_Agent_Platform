// 平台顶栏（企业级改版）：左区 返回键 / logo / 面包屑，右区 环境标识 / 帮助入口 / 用户身份。
// 旧实现只有左侧内容（justify-content: space-between 导致右半空白），本次补齐右区信息层级。
//
// 改版要点（change: redesign-frontend-home-and-shell）：
// - 高度 56 → 60px（--header-height 令牌，依赖处自动跟随）
// - sticky + 半透明底 + backdrop blur + 底部 1px 边框（样式见 layout.css）
// - 面包屑模块名可点击返回模块首页
// - 环境标识仅非生产构建渲染；用户身份未就绪时显示占位

import { useLocation, useNavigate } from 'react-router-dom';
import { BookOpen, Monitor, Moon, Rows3, Sun } from 'lucide-react';
import { getAgentByRoute, stripBasePath } from '../platform/registry';
import { useAuthStore } from '../store/authStore';
import { Badge, IconButton, Menu, Tooltip } from '../components/ui';
import { useTheme } from '../hooks/useTheme';
import { BackIcon, LogoIcon } from './icons';

/** 平台级页面（非能力域）的面包屑名。 */
const PLATFORM_PAGE_NAMES: Record<string, string> = {
  '/space': '个人空间',
};

/** 帮助入口目标（仓库 README）。 */
const HELP_URL = 'https://github.com/DesignAgentPlatform/README';

/** 环境标签：生产构建不暴露内部环境信息。 */
function envLabel(): string | null {
  const mode = import.meta.env.MODE;
  if (mode === 'production') return null;
  if (import.meta.env.DEV) return '开发';
  return mode;
}

export function AppHeader() {
  const navigate = useNavigate();
  const { pathname: rawPathname } = useLocation();
  // 剥离 basename（/design_agent）前缀后再做路由判定
  const pathname = stripBasePath(rawPathname);
  const isHome = pathname === '/';
  const currentAgent = getAgentByRoute(pathname);
  const moduleName = currentAgent?.title ?? PLATFORM_PAGE_NAMES[pathname];
  const loginName = useAuthStore((s) => s.guipUser?.loginName ?? '');
  const env = envLabel();
  const { theme, cycleTheme, density, setDensity } = useTheme();
  const ThemeIcon = theme === 'light' ? Sun : theme === 'dark' ? Moon : Monitor;
  const themeLabel = theme === 'light' ? '亮色' : theme === 'dark' ? '深色' : '跟随系统';

  return (
    <header className="app-header">
      <div className="header-left">
        <IconButton
          label="返回主页"
          icon={<BackIcon width={16} height={16} />}
          className={`header-back${isHome ? '' : ' visible'}`}
          onClick={() => navigate('/')}
        />
        <div
          className="header-logo"
          role="button"
          tabIndex={0}
          onClick={() => navigate('/')}
          onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault();
              navigate('/');
            }
          }}
        >
          <span className="header-logo-icon">
            <LogoIcon />
          </span>
          设计智能体
        </div>
        {moduleName && (
          <div className="header-title-current visible">
            <span>/</span>
            <button
              type="button"
              className="header-crumb"
              onClick={() => navigate(currentAgent ? currentAgent.route : pathname)}
            >
              {moduleName}
            </button>
          </div>
        )}
      </div>

      <div className="header-right">
        {env && (
          <Badge tone="neutral" size="sm" title={`当前构建模式：${env}`}>
            {env}
          </Badge>
        )}
        <Tooltip content={`主题：${themeLabel}（点击切换）`}>
          <IconButton
            label={`切换主题，当前${themeLabel}`}
            icon={<ThemeIcon size={16} />}
            onClick={cycleTheme}
          />
        </Tooltip>
        <Menu
          label="界面密度"
          icon={<Rows3 size={16} />}
          items={[
            {
              key: 'comfortable',
              label: '舒适',
              disabled: density === 'comfortable',
              onSelect: () => setDensity('comfortable'),
            },
            {
              key: 'compact',
              label: '紧凑',
              disabled: density === 'compact',
              onSelect: () => setDensity('compact'),
            },
          ]}
        />
        <Tooltip content="使用文档">
          <IconButton
            label="使用文档"
            icon={<BookOpen size={16} />}
            onClick={() => window.open(HELP_URL, '_blank', 'noopener,noreferrer')}
          />
        </Tooltip>
        <div className="header-user" title={loginName || undefined}>
          <span className="header-user__avatar" aria-hidden="true">
            {(loginName || '—').slice(0, 1).toUpperCase()}
          </span>
          <span className="header-user__name">{loginName || '—'}</span>
        </div>
      </div>
    </header>
  );
}
