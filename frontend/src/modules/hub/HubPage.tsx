// 首页（视觉稿：设计规范MD文档/index 2.html）。
//
// 位置：本页是**进入「网页原型界面生成助手」后的落地页**，路由 /hub：
//   卡片页 /（modules/home/HomePage）→ 点网页原型卡片 → /hub 本页
//   → 点「生成新原型」→ /ui 工作台。
//
// 与 design-ui-frontend 的首页是**同源两份**：那边挂在 "/"，这边挂在 "/hub"，
// 各自维持自己的 URL 前缀（/design_agent/ 与 /ui_agent/），不做跨应用跳转。
// 改视觉请两边一起改，否则两套入口会长得不一样。
//
// 本页自带导航，所以不套 PlatformLayout 里的 AppHeader —— 否则会出现上下两条导航。
// 路由层因此把 "/hub" 放在 PlatformLayout 之外（见 src/router.tsx）。
//
// 版式：单栏居中。标题 → 副标题 → 「选择创作方式」带线标签 → 两张入口卡 → 左下角用户数。
// 能力点放进各自卡片（此前是页面底部一排共用 chip），所以卡内不再有共用分隔线。

import type { ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { NotificationCenter } from '../../components/Common/NotificationCenter';
import { TaskCenter } from '../../components/Common/TaskCenter';
import { TaskReminder } from '../../components/Common/TaskReminder';
import { TaskRunningIndicator } from '../../components/Common/TaskRunningIndicator';
import { UsedUserCount } from '../../components/Common/UsedUserCount';
import './hubPage.css';

interface ChoiceDef {
  /** 卡片标题 */
  title: string;
  /** 卡片副文案 */
  desc: string;
  /** 卡内能力点 */
  feats: string[];
  /** 点击后去哪 */
  to: string;
  /** 无障碍描述（标题 + 副文案，读屏一句说完） */
  ariaLabel: string;
  icon: ReactNode;
}

const CHOICES: ChoiceDef[] = [
  {
    title: '生成新原型',
    desc: '描述需求，从零生成完整页面',
    feats: ['对话式生成', '实时预览', '一键下载'],
    to: '/ui',
    ariaLabel: '生成新原型：描述需求，从零生成完整页面',
    icon: (
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="m12 3 1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8L12 3Z" />
        <path d="m19 16 .8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8L19 16Z" />
      </svg>
    ),
  },
  {
    title: '存量页面编辑',
    desc: '上传现有页面，按需求持续改造',
    feats: ['文件上传', '迭代修改', '产物收藏'],
    // 存量页面编辑进 /ui-edit：独立 session_type，会话与生成互不可见
    to: '/ui-edit',
    ariaLabel: '存量页面编辑：上传现有页面，按需求持续改造',
    icon: (
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M12 20h9" />
        <path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L8 18l-4 1 1-4Z" />
      </svg>
    ),
  },
];

export function HubPage() {
  const navigate = useNavigate();

  return (
    <div className="hp-page">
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
            <span className="hp-brand-name">AI 设计</span>
            <span className="hp-brand-sep" aria-hidden="true" />
            <span className="hp-brand-sub">网页原型界面生成助手</span>
          </div>

          <nav className="hp-nav-right" aria-label="主导航">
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

      <main className="hp-main">
        <section className="hp-hero" aria-labelledby="hp-title">
          <div className="hp-eyebrow">
            <span className="hp-eyebrow-dot" />
            AI 驱动的 原型设计工作台
          </div>

          <h1 className="hp-title" id="hp-title">
            从零生成，
            <br />
            <span>或让存量页面焕新</span>
          </h1>

          <p className="hp-sub">选择你的创作方式，即刻开始设计</p>

          <div className="hp-choice-label">
            <span>选择创作方式</span>
          </div>

          <div className="hp-choices">
            {CHOICES.map((choice) => (
              <button
                key={choice.title}
                type="button"
                className="hp-choice"
                aria-label={choice.ariaLabel}
                onClick={() => navigate(choice.to)}
              >
                <span className="hp-choice-top">
                  <span className="hp-choice-icon">{choice.icon}</span>
                  <span className="hp-choice-arrow" aria-hidden="true">
                    <svg viewBox="0 0 24 24">
                      <path d="M7 17 17 7" />
                      <path d="M9 7h8v8" />
                    </svg>
                  </span>
                </span>

                <span className="hp-choice-title">{choice.title}</span>
                <span className="hp-choice-desc">{choice.desc}</span>

                <span className="hp-choice-feats">
                  {choice.feats.map((feat) => (
                    <span className="hp-choice-feat" key={feat}>
                      <i aria-hidden="true">✓</i>
                      {feat}
                    </span>
                  ))}
                </span>
              </button>
            ))}
          </div>
        </section>

        <footer className="hp-foot">
          <UsedUserCount />
        </footer>
      </main>
    </div>
  );
}
