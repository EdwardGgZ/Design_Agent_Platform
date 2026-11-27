// 平台顶栏（依据「饺小创 Dumpling Work」HTML 顶部导航栏视觉）。
// 保留 React 端既有交互（返回 / logo 跳转 / 面包屑），新增「个人空间」按钮。
// 样式从 styles/demo.css 迁出至本文件同级 AppHeader.css，便于维护。
//
// 离开守卫：在能力域工作台（原型设计 / 文本生成视频等）且当前会话 live 时，
// 点击「返回首页」或「个人空间」会中止会话 —— 先弹「确认中止会话」确认框
// （UI 照搬「确认弹窗中止会话.html」），确认后才跳转。

import { useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { releaseSessionWithGate } from '../platform/sessionRelease';
import { getAgentByRoute, stripBasePath } from '../platform/registry';
import { SessionLeaveConfirm } from '../components/Common/SessionLeaveConfirm';
import { NotificationCenter } from '../components/Common/NotificationCenter';
import { TaskCenter } from '../components/Common/TaskCenter';
import { TaskReminder } from '../components/Common/TaskReminder';
import { TaskRunningIndicator } from '../components/Common/TaskRunningIndicator';
import { useConversationStore } from '../store/conversationStore';
import { useSessionStore } from '../store/sessionStore';
import { useUiStore } from '../store/uiStore';
import { HomeIcon } from './icons';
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

/** 文生视频模块内视图切换（「个人空间」左侧，仅该模块渲染）：
 *  「文字图表视频」= 默认，现有三栏工作台；「人物场景视频」= 内嵌配置链接的新视图。 */
function VideoViewSwitch() {
  const videoViewMode = useUiStore((s) => s.videoViewMode);
  const setVideoViewMode = useUiStore((s) => s.setVideoViewMode);
  return (
    <div className="header-view-switch" role="group" aria-label="文生视频模块视图切换">
      <button
        type="button"
        className={`header-view-switch-btn${videoViewMode === 'text-chart' ? ' active' : ''}`}
        aria-pressed={videoViewMode === 'text-chart'}
        onClick={() => setVideoViewMode('text-chart')}
      >
        文字图表视频
      </button>
      <button
        type="button"
        className={`header-view-switch-btn${videoViewMode === 'person-scene' ? ' active' : ''}`}
        aria-pressed={videoViewMode === 'person-scene'}
        onClick={() => setVideoViewMode('person-scene')}
      >
        人物场景视频
      </button>
    </div>
  );
}

export function AppHeader() {
  const navigate = useNavigate();
  const { pathname: rawPathname } = useLocation();
  // 剥离 basename（/design_agent）前缀后再做路由判定，避免 basename 只影响匹配、pathname 仍含前缀
  const pathname = stripBasePath(rawPathname);
  const isHome = pathname === '/';
  const agentHere = getAgentByRoute(pathname);
  const moduleName = agentHere?.title ?? PLATFORM_PAGE_NAMES[pathname];
  // 文生视频模块内视图切换仅在该模块展示；其他模块 / 平台页面不渲染
  const isVideoModule = agentHere?.id === 'video-generation';

  // 当前会话正在生成（轮次执行中）且正处于能力域工作台时，离开需确认「中止会话」；
  // 空闲会话直接跳转不打扰
  const currentId = useSessionStore((s) => s.currentId);
  const isGenerating = useConversationStore((s) =>
    currentId ? (s.conversations[currentId]?.turnActive ?? false) : false,
  );
  const needLeaveConfirm = !!agentHere && isGenerating;

  // 离开文生视频模块即复位为默认视图「文字图表视频」：视图选择不跨模块残留，
  // 刷新 / 再次进入模块都从默认视图开始（与「会话栏 UI 状态不持久化」同一口径）。
  useEffect(() => {
    if (!isVideoModule) useUiStore.getState().setVideoViewMode('text-chart');
  }, [isVideoModule]);

  // 待跳转目标（确认后执行）
  const [pendingNav, setPendingNav] = useState<string | null>(null);
  const go = (path: string) => {
    if (needLeaveConfirm) {
      setPendingNav(path);
      return;
    }
    navigate(path);
  };

  return (
    <header className="app-header">
      <div className="header-left">

        <div
          className="header-logo"
          onClick={() => go('/')}
          title="返回首页"
        >
          <div className={`header-logo-icon${isHome ? ' is-home' : ''}`}>
            {isHome ? (
              <img src={`${import.meta.env.BASE_URL}jtyh.png`} className="header-logo-img" alt="AI设计" />
            ) : (
              <HomeIcon />
            )}
          </div>
          <div className="header-logo-text">
            <span className="header-logo-name">UI设计</span>
            <span className="header-logo-ename">UI Design</span>
          </div>
        </div>
        <div className={`header-title-current${moduleName ? ' visible' : ''}`}>
          <span>|</span>
          <span>{moduleName}</span>
        </div>
      </div>
      <div className="header-right">
        {isVideoModule && <VideoViewSwitch />}
        <TaskRunningIndicator />
        <TaskCenter />
        <TaskReminder />
        <NotificationCenter />
        <button
          type="button"
          className="header-library-btn"
          aria-label="打开个人空间"
          onClick={() => go('/space')}
        >
          <LibraryIcon />
          <span>个人空间</span>
        </button>
      </div>

      {/* live 会话离开确认（返回首页 / 个人空间）：确认后执行跳转 */}
      <SessionLeaveConfirm
        open={pendingNav !== null}
        onCancel={() => setPendingNav(null)}
        onConfirm={() => {
          const target = pendingNav;
          setPendingNav(null);
          // 本地收尾无条件执行（弹窗能弹出即说明本地 turnActive=true，
          // 与后端状态无关；条件挂在这个状态上会导致中断提示不插入、
          // 需刷新后才从后端回显）；deactivate 仅在容器仍 live 时调用
          if (currentId) {
            useConversationStore.getState().abortActiveTurn(currentId);
            if (agentHere) {
              // 释放必须走统一入口（闸门 + 串行确认 + in-flight 去重）：
              // 裸调 deactivate 会让跳转后页面的 WS 抢跑并撞并发准入。
              // 本页确认弹窗=用户主动切走自己的会话，force=true 授权中断生成中的轮次。
              void releaseSessionWithGate(currentId, agentHere.providers.session, { force: true });
            }
          }
          if (target) navigate(target);
        }}
      />
    </header>
  );
}
