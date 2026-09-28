// 模块卡片派生自 AgentRegistry + 平台级「个人空间」卡片。
// 禁止硬编码能力域清单（ design-agent-platform）。

import { useNavigate } from 'react-router-dom';
import { UNAVAILABLE_NOTICE, isAgentUnavailable, listAgents } from '../../platform/registry';
import { useUiStore } from '../../store/uiStore';
import { ArrowRightIcon } from '../../shared/icons';
import { moduleIconFor } from '../../shared/moduleIcon';
import './HomePage.css';

interface CardProps {
  iconClass: string;
  title: string;
  subtitle: string;
  description: string;
  tagText: string;
  onEnter: () => void;
  icon: React.ReactNode;
}

/** 按 iconClass 派生卡片 tag 文案（HTML 顶栏风格：AI · 类型）。 */
const TAG_MAP: Record<string, string> = {
  'icon-ui': 'AI · 页面设计',
  'icon-drawio': 'AI · 图表设计',
  'icon-video': 'AI · 视频创作',
  // 'icon-space': 'AI · 个人空间',
};

function ModuleCard({ iconClass, title, subtitle, description, tagText, onEnter, icon }: CardProps) {
  return (
    <article
      className="module-card"
      // onClick={onEnter}
      role="button"
      tabIndex={0}
    >
      <div className={`card-icon ${iconClass}`}>
        {icon}
      </div>
      <div className="card-content">
        <span className="card-tag">{tagText}</span>
        <h3 className="card-title">{title}</h3>
        <p className="card-subtitle">{subtitle}</p>
        <p className="card-desc">{description}</p>
        <button
          className="card-btn"
          type="button"
          // 阻止点击冒泡到 module-card，避免双触发 onEnter
          // onClick={(e) => e.stopPropagation()}
          onClick={onEnter}
        >
          <span>进入创作</span>
          <ArrowRightIcon />
        </button>
      </div>
    </article>
  );
}

export function HomePage() {
  const navigate = useNavigate();
  const showToast = useUiStore((s) => s.showToast);

  const handleEnter = (agentId: string, route: string, externalUrl?: string) => {
    // 暂未开放的能力域（status: 'disabled'，如 drawio / 视频）：仅提示，不进入工作台
    if (isAgentUnavailable(agentId)) {
      showToast({ level: 'info', message: UNAVAILABLE_NOTICE });
      return;
    }
    // 已拆分到独立应用的能力域（UI 原型 → /design_ui/）：**新标签页**打开，
    // 与「另一个服务」的定位一致 —— 本页留在原标签，两边历史完全独立，
    // 新前端里的后退键回不到这里。
    // 不能用 navigate()：目标不在本应用的路由表里。
    // 也不用 location.assign：那样两边共用一条浏览器历史，后退键能回来。
    // noopener：让新标签页拿不到 window.opener（注意此时 open() 恒返回 null，
    // 所以不能拿返回值判断是否被拦截 —— 点击触发的 open 不会被弹窗拦截器挡）。
    if (externalUrl) {
      window.open(externalUrl, '_blank', 'noopener');
      return;
    }
    navigate(route);
  };

  return (
    <section className="page-home view-fade-in">
      {/* 标题区（hero） */}
      <section className="hero">
        <div className="hero-eyebrow">
          <span className="dot" />
          <span>交通银行 · AI设计创作平台</span>
        </div>
        <h1 className="home-title">
          AI设计<span className="accent">工作台</span>
        </h1>
        <p className="home-subtitle">
          选择创作能力，开启 AI 智能设计<br />
          让每一个创意都能快速落地
        </p>
      </section>

      {/* 卡片网格 */}
      <div className="module-grid">
        {listAgents().map((agent) => {
          const Icon = moduleIconFor(agent.id);
          return (
            <ModuleCard
              key={agent.id}
              iconClass={agent.theme.iconClass}
              title={agent.title}
              subtitle={agent.subtitle}
              description={agent.description}
              tagText={TAG_MAP[agent.theme.iconClass] ?? 'AI · 智能设计'}
              onEnter={() => handleEnter(agent.id, agent.route, agent.externalUrl)}
              icon={<Icon />}
            />
          );
        })}
        {/* <ModuleCard
          iconClass="icon-space"
          title="个人空间"
          subtitle="作品管理与收藏"
          description="管理您的所有设计作品、历史会话与收藏资源，随时回溯创作历程。"
          tagText={TAG_MAP['icon-space'] ?? 'AI · 个人空间'}
          onEnter={() => navigate('/space')}
          icon={<SpaceModuleIcon />}
        /> */}
      </div>

      {/* 底部提示（footer-hint） */}
      <footer className="footer-hint">
        <p>
          <svg viewBox="0 0 24 24" strokeLinecap="round" strokeLinejoin="round">
            <path d="M20 7H4a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2z" />
            <polyline points="16 21 16 13 8 13 8 21" />
          </svg>
          所有生成作品可前往右上角「个人空间」统一管理、回溯历史
        </p>
      </footer>
    </section>
  );
}