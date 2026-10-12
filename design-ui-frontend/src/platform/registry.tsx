// AgentRegistry（ design-agent-platform §AgentRegistry 驱动的能力域清单）：
// 唯一的能力域清单。路由表、个人空间 tab MUST 派生自本注册表，
// 禁止在模块内硬编码兄弟模块的存在。
// 本工程自 2026-09-23 拆分为**单能力域**：只保留 ui-prototype，走真实
// session-service 适配器（createSessionServiceAdapter）。其余两个能力域
// （drawio-diagram / video-generation）由平台主前端（../frontend/）承载，
// 不在本工程内。

import { lazy } from 'react';
import { createSessionServiceAdapter } from './sessionServiceAdapter';
import type { AgentDescriptor } from './types';

const ModuleWorkspacePage = lazy(() =>
  import('../modules/workspace/ModuleWorkspacePage').then((m) => ({
    default: m.ModuleWorkspacePage,
  })),
);

const uiAdapter = createSessionServiceAdapter({ artifactMediaType: 'text/html', sessionType: 'design-taste-frontend' });

/** 注册顺序即个人空间 tab 顺序。 */
const AGENTS: AgentDescriptor[] = [
  {
    id: 'ui-prototype',
    title: '网页原型界面生成助手',
    subtitle: '交互式网页界面生成',
    description: '通过对话描述您的需求，AI智能生成网页UI界面，支持实时预览和多端适配。',
    maturity: 'ga',
    status: 'enabled',
    route: '/ui',
    sessionType: 'design-taste-frontend',
    theme: { iconClass: 'icon-ui' },
    artifactMediaTypes: ['text/html'],
    capabilities: { modelSwitch: true, approvals: true, upload: true },
    providers: uiAdapter,
    page: ModuleWorkspacePage,
    spaceTabLabel: '网页原型界面生成助手',
    examples: [
      '帮我设计一个 SaaS 数据看板首页，包含图表与侧边导航',
      '生成一个移动端个人中心页面，风格简洁现代',
      '设计一个产品落地页，突出核心卖点与行动按钮',
    ],
  },
];

/** 构建期 `VITE_DISABLED_MODULES=<id>[,<id>...]` 追加停用模块（不改代码即可关停）。 */
const ENV_DISABLED_IDS: ReadonlySet<string> = new Set(
  String(import.meta.env.VITE_DISABLED_MODULES ?? '')
    .split(',')
    .map((id) => id.trim())
    .filter(Boolean),
);

/** 暂未开放的能力域：各模块 status 字段 + 环境变量覆盖（未开放的排在清单末尾）。 */
const UNAVAILABLE_AGENT_IDS: ReadonlySet<string> = new Set(
  AGENTS.filter((a) => a.status === 'disabled' || ENV_DISABLED_IDS.has(a.id)).map((a) => a.id),
);

/** 模块是否暂未开放；个人空间 tab 等入口统一用它守卫。 */
export function isAgentUnavailable(id: string): boolean {
  return UNAVAILABLE_AGENT_IDS.has(id);
}

/** 暂未开放能力域的统一提示文案。 */
export const UNAVAILABLE_NOTICE = '该功能暂未开放，敬请期待！';

const byId = new Map(AGENTS.map((a) => [a.id, a]));
const byRoute = new Map(AGENTS.map((a) => [a.route, a]));

export function listAgents(): readonly AgentDescriptor[] {
  return AGENTS;
}

export function getAgent(id: string): AgentDescriptor | undefined {
  return byId.get(id);
}

/** 按 session_type 反查能力域（跨模块并发占用者文案用；本工程只含 ui，未知域返回 undefined）。 */
export function getAgentBySessionType(sessionType: string): AgentDescriptor | undefined {
  return AGENTS.find((a) => a.sessionType === sessionType);
}

/** 剥离 BrowserRouter basename（vite BASE_URL，含尾斜杠，如 /ui_agent/）前缀，
 * 得到路由匹配用路径（除去前缀后以 / 开头）。
 * 注：basename 只影响路由匹配，useLocation().pathname 仍含完整前缀。 */
export function stripBasePath(pathname: string): string {
  const base = import.meta.env.BASE_URL; // 保留尾斜杠，如 /ui_agent/
  if (!base || base === '/') return pathname;
  // 精确等于 basename（含尾斜杠，即首页 /ui_agent/）→ 返回根路径 /
  if (pathname === base) return '/';
  // 以 basename 开头（含尾斜杠，如 /ui_agent/ui）→ 剥离前缀
  if (pathname.startsWith(base)) return pathname.slice(base.length);
  return pathname;
}

export function getAgentByRoute(route: string): AgentDescriptor | undefined {
  // 兼容带 basename 前缀的 pathname（/ui_agent/ui → /ui），幂等安全
  const path = stripBasePath(route);
  if (byRoute.has(path)) return byRoute.get(path);
  // 会话详情 URL（/ui/:sid）：按能力域前缀匹配，sid 段由页面自行解析
  return AGENTS.find((a) => path.startsWith(`${a.route}/`));
}
