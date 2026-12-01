// 双专区首页（视觉稿：双专区首页_交行logo版_舒适留白.html）。
//
// 位置：本页是**进入「网页原型界面生成助手」后的落地页**，路由 /hub：
//   卡片页 /（modules/home/HomePage）→ 点网页原型卡片 → /hub 本页
//   → 点「生成新原型」→ /ui 工作台。
//
// 与新前端（design-ui-frontend）的首页是**同源两份**：那边挂在 "/"，这边挂在 "/hub"，
// 各自维持自己的 URL 前缀（/design_agent/ 与 /ui_agent/），不做跨应用跳转。
// 改视觉请两边一起改，否则两套入口会长得不一样。
//
// 本页自带导航，所以不套 PlatformLayout 里的 AppHeader —— 否则会出现上下两条导航。
// 路由层因此把 "/hub" 放在 PlatformLayout 之外（见 src/router.tsx）。
//
// 三个入口已接线：生成新原型 → /ui、存量页面编辑 → /ui-edit、个人空间 → /space。
// 「任务中心」与「公告通知」也已接线：分别展示生成 / 编辑进度和平台更新。

import { useRef, useState } from 'react';
import type { CSSProperties, KeyboardEvent } from 'react';
import { useNavigate } from 'react-router-dom';
import { NotificationCenter } from '../../components/Common/NotificationCenter';
import { TaskCenter } from '../../components/Common/TaskCenter';
import { TaskReminder } from '../../components/Common/TaskReminder';
import { TaskRunningIndicator } from '../../components/Common/TaskRunningIndicator';
import { UsedUserCount } from '../../components/Common/UsedUserCount';
import './hubPage.css';

type PreviewKey = 'dashboard' | 'mobile' | 'form';

interface PreviewDef {
  key: PreviewKey;
  /** 底部 tab 上的短名 */
  tabName: string;
  /** 右上角「当前预览」标题 */
  title: string;
  /** 浏览器地址栏文案 */
  url: string;
  accent: string;
  accentSoft: string;
}

/** 顺序即叠放顺序：active 在最上层，其下一个是 next（右后方），其余为 prev。 */
const ORDER: PreviewKey[] = ['dashboard', 'mobile', 'form'];

const PREVIEWS: Record<PreviewKey, PreviewDef> = {
  dashboard: {
    key: 'dashboard',
    tabName: '数据看板',
    title: '业务运营看板',
    url: 'design-agent / 数据看板.html',
    accent: '#2f9e77',
    accentSoft: '#cdeade',
  },
  mobile: {
    key: 'mobile',
    tabName: '移动端页面',
    title: '移动端服务页面',
    url: 'design-agent / 移动服务.html',
    accent: '#4f7cff',
    accentSoft: '#dce6ff',
  },
  form: {
    key: 'form',
    tabName: '客户表单',
    title: '客户信息表单',
    url: 'design-agent / 客户表单.html',
    accent: '#d97706',
    accentSoft: '#f7d9c1',
  },
};

const FEATURES = ['支持文件上传', '实时预览', '产物收藏', '一键下载'];

/** 浏览器窗口的标题栏（三个预览共用）。 */
function BrowserBar({ url }: { url: string }) {
  return (
    <div className="hp-bar">
      <span className="hp-dot" style={{ background: '#f87171' }} />
      <span className="hp-dot" style={{ background: '#fbbf24' }} />
      <span className="hp-dot" style={{ background: '#34d399' }} />
      <span className="hp-url">{url}</span>
    </div>
  );
}

/** 预览一：运营看板（KPI + 柱状 + 环形）。 */
function DashboardScreen() {
  return (
    <div className="hp-screen">
      <div className="hp-s-head">
        <div className="hp-s-title">业务运营看板</div>
        <div className="hp-s-chip">AI 生成</div>
      </div>
      <div className="hp-kpis">
        <div className="hp-kpi">
          <b>12,480</b>
          <span>活跃用户</span>
        </div>
        <div className="hp-kpi">
          <b>98.6%</b>
          <span>服务可用性</span>
        </div>
        <div className="hp-kpi">
          <b>¥ 3.2M</b>
          <span>本月交易额</span>
        </div>
      </div>
      <div className="hp-chart-row">
        <div className="hp-bars">
          <i />
          <i />
          <i />
          <i />
          <i />
          <i />
        </div>
        <div className="hp-ring">
          <div className="hp-ring-svg">
            <div className="hp-ring-inner">68%</div>
          </div>
        </div>
      </div>
      <div className="hp-s-tags">
        <span>响应式布局</span>
        <span>多端适配</span>
        <span>可直接交付</span>
      </div>
    </div>
  );
}

/** 预览二：移动端页面（手机壳 + 组件规范）。 */
function MobileScreen() {
  return (
    <div className="hp-mini">
      <div className="hp-mini-title">移动端服务页面</div>
      <div className="hp-mini-sub">自适应布局，多端一致体验</div>
      <div className="hp-mini-grid">
        <div className="hp-mini-panel">
          <div className="hp-mini-phone">
            <div className="hp-mini-phone-head" />
            <div className="hp-mini-phone-line" />
            <div className="hp-mini-phone-line short" />
            <div className="hp-mini-phone-line" />
            <div className="hp-mini-phone-button" />
          </div>
        </div>
        <div className="hp-mini-panel">
          <div className="hp-mini-panel-title">组件规范</div>
          <div className="hp-mini-stat">
            <span>导航</span>
            <b>顶部</b>
          </div>
          <div className="hp-mini-stat">
            <span>栅格</span>
            <b>12 列</b>
          </div>
          <div className="hp-mini-stat">
            <span>圆角</span>
            <b>12 px</b>
          </div>
          <div className="hp-mini-stat">
            <span>间距</span>
            <b>8 px</b>
          </div>
        </div>
      </div>
    </div>
  );
}

/** 预览三：客户信息表单（表单骨架 + 录入进度）。 */
function FormScreen() {
  return (
    <div className="hp-mini">
      <div className="hp-mini-title">客户信息表单</div>
      <div className="hp-mini-sub">结构化录入，自动校验必填项</div>
      <div className="hp-mini-grid">
        <div className="hp-mini-panel">
          <div className="hp-mini-panel-title">基础信息</div>
          <div className="hp-mini-field" />
          <div className="hp-mini-field" />
          <div className="hp-mini-field" />
          <div className="hp-mini-button" />
        </div>
        <div className="hp-mini-panel">
          <div className="hp-mini-panel-title">录入进度</div>
          <div className="hp-mini-stat">
            <span>已完成</span>
            <b>8 / 10</b>
          </div>
          <div className="hp-mini-stat">
            <span>待补充</span>
            <b>2 项</b>
          </div>
          <div className="hp-mini-stat">
            <span>校验结果</span>
            <b>通过</b>
          </div>
        </div>
      </div>
    </div>
  );
}

const SCREENS: Record<PreviewKey, () => React.JSX.Element> = {
  dashboard: DashboardScreen,
  mobile: MobileScreen,
  form: FormScreen,
};

export function HubPage() {
  const navigate = useNavigate();
  const [active, setActive] = useState<PreviewKey>('dashboard');
  const tabRefs = useRef<Partial<Record<PreviewKey, HTMLButtonElement | null>>>({});

  const activeIndex = ORDER.indexOf(active);
  const activeDef = PREVIEWS[active];

  /** 卡片叠放状态：当前 active，下一个 next，剩下的是 prev。 */
  const stateOf = (key: PreviewKey): 'active' | 'next' | 'prev' => {
    const index = ORDER.indexOf(key);
    if (index === activeIndex) return 'active';
    if (index === (activeIndex + 1) % ORDER.length) return 'next';
    return 'prev';
  };

  /** 键盘切换：←/→ 循环，Home/End 跳首尾（与视觉稿一致）。 */
  const handleTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    let nextIndex = index;
    if (event.key === 'ArrowRight') nextIndex = (index + 1) % ORDER.length;
    else if (event.key === 'ArrowLeft') nextIndex = (index - 1 + ORDER.length) % ORDER.length;
    else if (event.key === 'Home') nextIndex = 0;
    else if (event.key === 'End') nextIndex = ORDER.length - 1;
    else return;

    event.preventDefault();
    const nextKey = ORDER[nextIndex];
    setActive(nextKey);
    tabRefs.current[nextKey]?.focus();
  };

  return (
    <div className="hp-page" style={{ '--active-accent': activeDef.accent } as CSSProperties}>
      <header className="hp-nav">
        <div className="hp-nav-inner">
          <div
            className="hp-brand"
            role="button"
            tabIndex={0}
            aria-label="返回首页"
            onClick={() => navigate('/')}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                navigate('/');
              }
            }}
          >
            <img className="hp-logo" src={`${import.meta.env.BASE_URL}jtyh.png`} alt="交通银行" />
            <span className="hp-brand-name">UI设计创作平台</span>
          </div>

          <nav className="hp-nav-right" aria-label="主导航">
            <div className="hp-nav-caps">
              <button type="button" className="hp-nav-cap" onClick={() => navigate('/ui')}>
                生成新原型
              </button>
              {/* 存量页面编辑：进 /ui-edit（独立 session_type，会话与生成互不可见） */}
              <button
                type="button"
                className="hp-nav-cap"
                onClick={() => navigate('/ui-edit')}
              >
                存量页面编辑
              </button>
            </div>
            <button type="button" className="hp-nav-link" onClick={() => navigate('/space')}>
              个人空间
            </button>
            {/* 任务状态与平台公告分开显示 */}
            <TaskRunningIndicator />
            <TaskCenter variant="nav" />
            <TaskReminder />
            <NotificationCenter variant="nav" />
          </nav>
        </div>
      </header>

      <main className="hp-hero">
        <section className="hp-left" aria-labelledby="hp-title">
          <div className="hp-eyebrow">
            <span className="hp-eyebrow-dot" />
            AI 驱动的 原型设计工作台
          </div>
          <h1 className="hp-title" id="hp-title">
            从零生成，
            <br />
            <span>或让存量页面焕新</span>
          </h1>

          <div className="hp-choice-label">选择你的创作方式</div>
          <div className="hp-choices">
            <button
              type="button"
              className="hp-choice"
              aria-label="生成新原型：描述需求，从零生成完整页面"
              onClick={() => navigate('/ui')}
            >
              <span className="hp-choice-top">
                <span className="hp-choice-icon">
                  <svg viewBox="0 0 24 24" aria-hidden="true">
                    <path d="m12 3 1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8L12 3Z" />
                    <path d="m19 16 .8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8L19 16Z" />
                  </svg>
                </span>
                <span className="hp-choice-arrow" aria-hidden="true">
                  ↗
                </span>
              </span>
              <span className="hp-choice-title">生成新原型</span>
              <span className="hp-choice-desc">描述需求，从零生成完整页面</span>
            </button>

            {/* 存量页面编辑：上传现有页面按需求改造（去掉 is-idle 才有 hover 抬升） */}
            <button
              type="button"
              className="hp-choice"
              aria-label="存量页面编辑：上传现有页面，按需求持续改造"
              onClick={() => navigate('/ui-edit')}
            >
              <span className="hp-choice-top">
                <span className="hp-choice-icon">
                  <svg viewBox="0 0 24 24" aria-hidden="true">
                    <path d="M12 20h9" />
                    <path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L8 18l-4 1 1-4Z" />
                  </svg>
                </span>
                <span className="hp-choice-arrow" aria-hidden="true">
                  ↗
                </span>
              </span>
              <span className="hp-choice-title">存量页面编辑</span>
              <span className="hp-choice-desc">上传现有页面，按需求持续改造</span>
            </button>
          </div>

          <div className="hp-divider" />
          <div className="hp-feats">
            {FEATURES.map((feat) => (
              <span className="hp-feat" key={feat}>
                <span className="hp-feat-ic">✓</span>
                {feat}
              </span>
            ))}
          </div>
          <UsedUserCount />
        </section>

        <section className="hp-right" aria-label="可切换的原型预览示例">
          <div className="hp-preview-meta" aria-live="polite">
            <div>
              <span className="hp-kicker">当前预览</span>
              <strong className="hp-preview-title">{activeDef.title}</strong>
            </div>
            <span className="hp-count">
              <b>{String(activeIndex + 1).padStart(2, '0')}</b> / 03
            </span>
          </div>

          <div className="hp-stack">
            {ORDER.map((key) => {
              const def = PREVIEWS[key];
              const Screen = SCREENS[key];
              const state = stateOf(key);
              return (
                <article
                  key={key}
                  id={`hp-preview-${key}`}
                  className="hp-browser"
                  data-state={state}
                  role="tabpanel"
                  aria-labelledby={`hp-tab-${key}`}
                  aria-hidden={state !== 'active'}
                  style={
                    {
                      '--accent': def.accent,
                      '--accent-soft': def.accentSoft,
                    } as CSSProperties
                  }
                >
                  <BrowserBar url={def.url} />
                  <Screen />
                </article>
              );
            })}
          </div>

          <div className="hp-tabs" role="tablist" aria-label="切换原型预览页面">
            {ORDER.map((key, index) => {
              const def = PREVIEWS[key];
              const selected = key === active;
              return (
                <button
                  key={key}
                  id={`hp-tab-${key}`}
                  ref={(el) => {
                    tabRefs.current[key] = el;
                  }}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  aria-controls={`hp-preview-${key}`}
                  tabIndex={selected ? 0 : -1}
                  className={`hp-tab${selected ? ' is-active' : ''}`}
                  style={{ '--tab-accent': def.accent } as CSSProperties}
                  onMouseEnter={() => setActive(key)}
                  onFocus={() => setActive(key)}
                  onClick={() => setActive(key)}
                  onKeyDown={(event) => handleTabKeyDown(event, index)}
                >
                  <span className="hp-tab-number">{String(index + 1).padStart(2, '0')}</span>
                  <span className="hp-tab-dot" />
                  <span className="hp-tab-name">{def.tabName}</span>
                </button>
              );
            })}
          </div>

          <div className="hp-hint">
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="m5 3 14 9-7 1-3 7Z" />
            </svg>
            悬停或点击切换，也可使用键盘方向键
          </div>
        </section>
      </main>
    </div>
  );
}
