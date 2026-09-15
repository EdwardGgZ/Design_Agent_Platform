// AgentRegistry（spec: design-agent-platform §AgentRegistry 驱动的能力域清单）：
// 唯一的能力域清单。主页模块卡片、路由表、个人空间 tab MUST 派生自本注册表，
// 禁止在模块内硬编码兄弟模块的存在。
// 三个能力域（ui-prototype / drawio-diagram / video-generation）统一走真实
// session-service 适配器（createSessionServiceAdapter），仅产物媒体类型不同。

import { lazy } from 'react';
import { createSessionServiceAdapter } from './sessionServiceAdapter';
import type { AgentDescriptor } from './types';

const ModuleWorkspacePage = lazy(() =>
  import('../modules/workspace/ModuleWorkspacePage').then((m) => ({
    default: m.ModuleWorkspacePage,
  })),
);

const uiAdapter = createSessionServiceAdapter({ artifactMediaType: 'text/html', sessionType: 'design-taste-frontend' });
const drawioAdapter = createSessionServiceAdapter({ artifactMediaType: 'image/svg+xml', sessionType: 'drawio-skill' });
const videoAdapter = createSessionServiceAdapter({ artifactMediaType: 'video/mp4', sessionType: 'hyperframes' });

/** 注册顺序即主页卡片 / 个人空间 tab 顺序。 */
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
  {
    id: 'drawio-diagram',
    title: 'Drawio设计',
    subtitle: '流程图与架构图生成',
    description: 'AI辅助绘制流程图、架构图、思维导图等可视化图表，提升文档表达力。',
    maturity: 'ga',
    status: 'disabled',
    route: '/drawio',
    sessionType: 'drawio-skill',
    theme: { iconClass: 'icon-drawio' },
    artifactMediaTypes: ['image/svg+xml'],
    capabilities: { modelSwitch: true, approvals: true, upload: true },
    providers: drawioAdapter,
    page: ModuleWorkspacePage,
    spaceTabLabel: 'Drawio设计',
    examples: [
      '绘制一个用户登录认证的时序图',
      '帮我画一个微服务架构图，包含网关、服务注册与配置中心',
      '画一张电商下单流程的泳道图',
    ],
  },
  {
    id: 'video-generation',
    title: '文本生成视频',
    subtitle: 'AI视频内容创作',
    description: '输入文本描述即可生成视频内容，支持多种风格与场景，快速产出创意视频。',
    maturity: 'ga',
    status: 'disabled',
    route: '/video',
    sessionType: 'hyperframes',
    theme: { iconClass: 'icon-video' },
    artifactMediaTypes: ['video/mp4'],
    capabilities: { modelSwitch: true, approvals: true, upload: true, multiRoundPreview: false },
    providers: videoAdapter,
    page: ModuleWorkspacePage,
    spaceTabLabel: '文本生成视频',
    examples: [
      '生成一个 15 秒的科技感产品宣传视频',
      '做一个 30 秒的城市夜景延时摄影风格短片',
      '生成一段 20 秒的卡通角色早餐日常动画',
    ],
  },
];

/**
 * 构建期环境变量一键停用模块：逗号分隔的能力域 id，例如
 *   VITE_DISABLED_MODULES=video-generation,drawio-diagram
 * 与各模块的 status 字段取并集 —— 便于按部署环境关停模块而无需改代码。
 */
const ENV_DISABLED_IDS: ReadonlySet<string> = new Set(
  String(import.meta.env.VITE_DISABLED_MODULES ?? '')
    .split(',')
    .map((id) => id.trim())
    .filter(Boolean),
);

/**
 * 暂未开放的能力域集合：**由各模块的 status 字段派生**（能力域清单是唯一事实源），
 * 并叠加 VITE_DISABLED_MODULES 覆盖。入口（主页卡片 / 个人空间 tab）据此仅弹提示、
 * 不进入工作台。
 *
 * 一键调整模块开关（任选其一，都是一处改动）：
 *   1. 改模块自己的声明：``status: 'disabled' | 'enabled'``（推荐，见上方 AGENTS）；
 *   2. 不改代码：构建时给 ``VITE_DISABLED_MODULES=<id>[,<id>...]``。
 * 注册表顺序约定：暂未开放的模块排在清单末尾（主页卡片 / 空间 tab 顺序同此）。
 */
export const UNAVAILABLE_AGENT_IDS: ReadonlySet<string> = new Set(
  AGENTS.filter((a) => a.status === 'disabled' || ENV_DISABLED_IDS.has(a.id)).map((a) => a.id),
);

/** 模块是否暂未开放（含环境变量覆盖）；各入口守卫统一调用本函数。 */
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

/** 剥离 BrowserRouter basename（vite BASE_URL，含尾斜杠，如 /design_agent/）前缀，
 * 得到路由匹配用路径（除去前缀后以 / 开头）。
 * 注：basename 只影响路由匹配，useLocation().pathname 仍含完整前缀。 */
export function stripBasePath(pathname: string): string {
  const base = import.meta.env.BASE_URL; // 保留尾斜杠，如 /design_agent/
  if (!base || base === '/') return pathname;
  // 精确等于 basename（含尾斜杠，即首页 /design_agent/）→ 返回根路径 /
  if (pathname === base) return '/';
  // 以 basename 开头（含尾斜杠，如 /design_agent/video）→ 剥离前缀
  if (pathname.startsWith(base)) return pathname.slice(base.length);
  return pathname;
}

export function getAgentByRoute(route: string): AgentDescriptor | undefined {
  // 兼容带 basename 前缀的 pathname（/design_agent/video → /video），幂等安全
  const path = stripBasePath(route);
  if (byRoute.has(path)) return byRoute.get(path);
  // 会话详情 URL（/ui/:sid）：按能力域前缀匹配，sid 段由页面自行解析
  return AGENTS.find((a) => path.startsWith(`${a.route}/`));
}
