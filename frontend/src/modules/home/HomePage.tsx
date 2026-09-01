// 主页（企业级改版）：能力域卡片派生自 AgentRegistry + 平台级「个人空间」卡片。
// 禁止硬编码能力域清单（spec: design-agent-platform）。
//
// 改版要点（change: redesign-frontend-home-and-shell）：
// - 卡片由「大面积高饱和渐变色块」改为「白底卡片 + 48×48 小渐变图标块」
// - 卡片经 Card 原语渲染，天然具备 role=button + tabIndex + onKeyDown
//   （修复旧实现「有 role=button 却无键盘处理」的缺陷）
// - 新增「继续上次」（跨能力域最近会话，禁止写 useSessionStore）
// - 新增「使用概览」（只读 GET /v1/stats/overview，失败静默隐藏）

import { useNavigate } from 'react-router-dom';
import {
  getAgentBySessionType,
  listAgents,
} from '../../platform/registry';
import type { AgentDescriptor } from '../../platform/types';
import { ArrowRightIcon, SpaceModuleIcon } from '../../shared/icons';
import { moduleIconFor } from '../../shared/moduleIcon';
import { Badge, Card, Skeleton } from '../../components/ui';
import type { SessionSummary } from '../../types/api';
import { formatRelativeTime } from '../../utils/format';
import { UsageOverview } from './UsageOverview';
import { useRecentSessions } from './useRecentSessions';

interface CardEntry {
  key: string;
  iconClass: string;
  title: string;
  subtitle: string;
  description: string;
  /** 卡片底部标签（AgentDescriptor.spaceTabLabel 可选）。 */
  badge?: string;
  onEnter: () => void;
  icon: React.ReactNode;
}

function ModuleCard({ entry }: { entry: CardEntry }) {
  return (
    <Card
      className="module-card"
      hoverable
      onClick={entry.onEnter}
      ariaLabel={`进入${entry.title}`}
    >
      <div className={`module-card-tile ${entry.iconClass}`}>
        {entry.icon}
      </div>
      <div className="module-card__title">{entry.title}</div>
      <div className="module-card__subtitle">{entry.subtitle}</div>
      <p className="module-card__desc">{entry.description}</p>
      <div className="module-card__footer">
        {entry.badge && (
          <Badge tone="neutral" size="sm">
            {entry.badge}
          </Badge>
        )}
        <span className="module-card__enter">
          进入模块
          <ArrowRightIcon />
        </span>
      </div>
    </Card>
  );
}

/** 「继续上次」条目：会话 → 能力域路由。 */
function RecentItem({
  session,
  onOpen,
}: {
  session: SessionSummary;
  onOpen: (session: SessionSummary) => void;
}) {
  const agent = getAgentBySessionType(session.session_type);
  if (!agent) return null;
  const Icon = moduleIconFor(agent.id);
  const title = (session.title ?? '').trim() || '新会话';
  return (
    <button type="button" className="home-recent-item" onClick={() => onOpen(session)}>
      <span className={`home-recent-item__icon ${agent.theme.iconClass}`}>
        <Icon />
      </span>
      <span className="home-recent-item__body">
        <span className="home-recent-item__title">{title}</span>
        <span className="home-recent-item__meta">
          {agent.title} · {formatRelativeTime(session.last_active_at)} · {session.turn_count} 轮
        </span>
      </span>
    </button>
  );
}

export function HomePage() {
  const navigate = useNavigate();
  const recent = useRecentSessions();

  const entries: CardEntry[] = listAgents().map((agent: AgentDescriptor) => ({
    key: agent.id,
    iconClass: agent.theme.iconClass,
    title: agent.title,
    subtitle: agent.subtitle,
    description: agent.description,
    badge: agent.spaceTabLabel,
    onEnter: () => navigate(agent.route),
    icon: (() => {
      const Icon = moduleIconFor(agent.id);
      return <Icon />;
    })(),
  }));

  // 个人空间为平台级页面（非能力域），排末位
  entries.push({
    key: 'space',
    iconClass: 'icon-space',
    title: '个人空间',
    subtitle: '作品管理与收藏',
    description: '管理您的所有设计作品、历史会话与收藏资源，随时回溯创作历程。',
    badge: '作品管理',
    onEnter: () => navigate('/space'),
    icon: <SpaceModuleIcon />,
  });

  return (
    <section className="page-home view-fade-in">
      <header className="home-hero">
        <h1 className="home-title">设计智能体工作台</h1>
        <p className="home-subtitle">选择一个设计模块，开始您的创作之旅</p>
        <UsageOverview />
      </header>

      {recent.loading && (
        <section className="home-recent" aria-hidden="true">
          <Skeleton variant="text" width={96} />
          <Skeleton variant="rect" height={56} />
        </section>
      )}

      {!recent.loading && recent.items.length > 0 && (
        <section className="home-recent">
          <h2 className="home-section-title">继续上次</h2>
          <div className="home-recent-list">
            {recent.items.map((session) => (
              <RecentItem
                key={session.session_id}
                session={session}
                onOpen={(s) => {
                  const agent = getAgentBySessionType(s.session_type);
                  if (agent) navigate(`${agent.route}/${s.session_id}`);
                }}
              />
            ))}
          </div>
        </section>
      )}

      <section className="home-modules">
        <h2 className="home-section-title">能力模块</h2>
        <div className="module-grid">
          {entries.map((entry) => (
            <ModuleCard key={entry.key} entry={entry} />
          ))}
        </div>
      </section>
    </section>
  );
}
