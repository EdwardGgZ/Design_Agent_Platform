// 模块卡片派生自 AgentRegistry + 平台级「个人空间」卡片。
// 禁止硬编码能力域清单（ design-agent-platform）。

import { useNavigate } from 'react-router-dom';
import { UNAVAILABLE_NOTICE, isAgentUnavailable, listAgents } from '../../platform/registry';
import type { AgentDescriptor } from '../../platform/types';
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
  'icon-ui': 'UI · 页面设计',
  'icon-drawio': 'UI · 图表设计',
  'icon-video': 'UI · 视频创作',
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

  const handleEnter = (agent: AgentDescriptor) => {
    // 暂未开放的能力域（status: 'disabled'，如 drawio / 视频）：仅提示，不进入工作台
    if (isAgentUnavailable(agent.id)) {
      showToast({ level: 'info', message: UNAVAILABLE_NOTICE });
      return;
    }
    // 配了 entryRoute 的能力域（网页原型 → /hub 双专区首页）先落到入口页，
    // 由入口页再进工作台；其余能力域直接进各自工作台。
    navigate(agent.entryRoute ?? agent.route);
  };

  return (
    <section className="page-home view-fade-in">
      {/* 标题区（hero） */}
      <section className="hero">
        <div className="hero-eyebrow">
          <span className="dot" />
          <span>交通银行 · UI设计创作平台</span>
        </div>
        <h1 className="home-title">
          UI设计<span className="accent">工作台</span>
        </h1>
        <p className="home-subtitle">
          选择创作能力，开启 UI 智能设计<br />
          让每一个创意都能快速落地
        </p>
      </section>

      {/* 卡片网格 */}
      <div className="module-grid">
        {listAgents()
          // hideFromHome 的能力域（存量页面编辑）入口在双专区首页，不在卡片页
          .filter((agent) => !agent.hideFromHome)
          .map((agent) => {
            const Icon = moduleIconFor(agent.id);
            return (
              <ModuleCard
                key={agent.id}
                iconClass={agent.theme.iconClass}
                title={agent.title}
                subtitle={agent.subtitle}
                description={agent.description}
                tagText={TAG_MAP[agent.theme.iconClass] ?? 'UI · 智能设计'}
                onEnter={() => handleEnter(agent)}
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