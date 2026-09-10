// 历史会话面板（通用工作台）：服务端权威分页 + 新建会话按钮。
// 呈现层不暴露会话 id / 内部状态：列表项仅展示标题（title ?? 新会话）、
// 相对时间与轮次数 + 状态圆点（live 呼吸绿 / cold 空心灰），
// 关闭操作经确认对话框（文案不携带 sid），悬停时才显示。

import { Loader2, Plus, RefreshCw, X } from 'lucide-react';
import { useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { ConfirmDialog } from '../../components/Common/ConfirmDialog';
import { SessionLeaveConfirm } from '../../components/Common/SessionLeaveConfirm';
import { loadMoreSessions, refreshSessionList } from '../../hooks/useSessionList';
import { useCloseSession } from '../../hooks/useCloseSession';
import { useAuthStore } from '../../store/authStore';
import { useConversationStore } from '../../store/conversationStore';
import { getAgentByRoute } from '../../platform/registry';
import { releaseSessionWithGate } from '../../platform/sessionRelease';
import { useSessionHandoffStore } from '../../store/sessionHandoffStore';
import { useSessionStore } from '../../store/sessionStore';
import { useWsStore } from '../../store/wsStore';
import { canConnectSession } from '../../types/session';
import { formatRelativeTime } from '../../utils/format';
import './sessionHistory.css';

/** 列表项展示名：后端未提供标题时回退「新会话」。 */
function sessionDisplayName(title: string | null | undefined): string {
  return (title ?? '').trim() || '新会话';
}

export interface SessionHistoryProps {
  /** 点击「新建会话」直接创建（无弹窗）；未提供时按钮禁用。 */
  onNewSession?: () => void;
  /** 创建会话进行中（按钮 loading）。 */
  creating?: boolean;
  /** 收起面板（产物预览展开时）：宽度归零让位给对话区，关闭预览后恢复。 */
  collapsed?: boolean;
}

/**
 * 会话状态圆点：live 呼吸绿 / 接入中与创建中呼吸琥珀 / 其余空心灰。
 * 「接入中」覆盖 WS 建连、重连与等待上一个会话释放后接入等情形 ——
 * 切换会话后服务端真正 live 之前先给出即时反馈，就绪即转绿。
 */
function StatusDot({ phase }: { phase: 'live' | 'connecting' | 'creating' | 'idle' }) {
  const title =
    phase === 'live'
      ? '进行中'
      : phase === 'connecting'
        ? '正在接入…'
        : phase === 'creating'
          ? '正在创建…'
          : '已归档';
  return (
    <span
      className={`history-dot${phase === 'idle' ? '' : ` ${phase === 'creating' ? 'connecting' : phase}`}`}
      title={title}
      aria-hidden
    />
  );
}

export function SessionHistory({
  onNewSession,
  creating = false,
  collapsed = false,
}: SessionHistoryProps) {
  const navigate = useNavigate();
  const location = useLocation();
  const agent = getAgentByRoute(location.pathname);
  const sessions = useSessionStore((s) => s.sessions);
  const order = useSessionStore((s) => s.order);
  const currentId = useSessionStore((s) => s.currentId);
  const loading = useSessionStore((s) => s.loading);
  const loadingMore = useSessionStore((s) => s.loadingMore);
  const hasMore = useSessionStore((s) => s.hasMore);
  const total = useSessionStore((s) => s.total);
  const selectSession = useSessionStore((s) => s.selectSession);
  const userName = useAuthStore((s) => s.guipUser?.userName || s.guipUser?.loginName || '');
  const linkedOrgName = useAuthStore((s) => s.guipUser?.linkedOrgName || '');
  // 身份栏渲染「中文名|所属部门」；机构缺失只显中文名（不展示 loginName）
  const displayName = linkedOrgName ? `${userName}|${linkedOrgName}` : userName;
  const { pendingSid, requestClose, confirmClose, cancelClose } = useCloseSession();
  // 接入/释放判定数据源：WS 状态表 + 交接闸门的释放中会话表
  const wsStatuses = useWsStore((s) => s.status);
  const pendingReleases = useSessionHandoffStore((s) => s.pending);

  // ── 离开守卫：当前会话正在生成（轮次执行中）时，切换 / 新建需先确认「中止会话」──
  // 空闲会话直接切换不打扰；确认后执行原动作（切走即释放容器，执行中任务被中断）。
  const [pendingLeave, setPendingLeave] = useState<
    { kind: 'switch'; sid: string } | { kind: 'new' } | null
  >(null);
  const isGenerating = useConversationStore((s) =>
    currentId ? (s.conversations[currentId]?.turnActive ?? false) : false,
  );
  // ── 交接锁定：以下任一状态时禁止点击其他会话切换 ──
  // - 新建创建中（optimistic 占位 / POST 未返回）
  // - 有会话释放中（deactivate 未确认落地，含当前会话自己）
  // - 当前会话接入未就绪（黄标等待：WS 尚未 ready）
  // 切换在后端是昂贵操作（容器归还 + 存档 + 重新分配 + --resume 重注水），
  // 交接期间锁定保证各会话的释放/接入严格串行、互不踩踏。
  // 当前会话的「关闭（退出）」与会话内「中断」不受影响。
  const pendingCount = Object.keys(pendingReleases).length;
  const currentConnecting =
    currentId != null &&
    (() => {
      const s = sessions[currentId];
      // 只读 / 终态会话本就不建 WS，不纳入锁定
      if (!s || !canConnectSession(s)) return false;
      const ws = wsStatuses[currentId];
      return ws === undefined || ws === 'connecting' || ws === 'reconnecting';
    })();
  const handoffLocked = creating || pendingCount > 0 || currentConnecting;

  /** 打开历史会话：选中并同步 URL（/route/:sid），URL 为选中会话唯一真相。 */
  const openSession = (sid: string) => {
    // 乐观占位（创建中）：仅是列表反馈，不可进入
    if (useSessionStore.getState().sessions[sid]?.optimistic) return;
    if (sid !== currentId && isGenerating) {
      setPendingLeave({ kind: 'switch', sid });
      return;
    }
    selectSession(sid);
    if (agent) navigate(`${agent.route}/${sid}`);
  };

  const handleNewSession = () => {
    if (isGenerating) {
      setPendingLeave({ kind: 'new' });
      return;
    }
    onNewSession?.();
  };

  return (
    <aside
      className="panel-history"
      aria-label="历史会话"
      // 收起时宽度归零，把空间让给对话区（panel-chat 为 flex:1，自然左移贴边）。
      //
      // 内联 style 而非工具类的原因：demo.css 在 index.css 中于 Tailwind 之后
      // import，同为单类选择器时后者胜出，.panel-history 的固定 240px 会覆盖
      // 任何 Tailwind 宽度类。展开态不设内联值，继续走 demo.css 的响应式断点。
      //
      // visibility 收尾：宽度动画走完后置 hidden，一次性隔离鼠标、键盘 Tab 与
      // 读屏（比 aria-hidden + pointer-events 更彻底，且规避「aria-hidden 内含
      // 可聚焦元素」的反模式）。延迟 0.35s 与 --transition-panel 时长一致。
      style={
        collapsed
          ? {
              width: 0,
              minWidth: 0,
              borderRightWidth: 0,
              opacity: 0,
              visibility: 'hidden',
              transition:
                'width var(--transition-panel), min-width var(--transition-panel), border-width var(--transition-panel), opacity var(--transition-panel), visibility 0s linear 0.35s',
            }
          : {
              visibility: 'visible',
              transition:
                'width var(--transition-panel), min-width var(--transition-panel), border-width var(--transition-panel), opacity var(--transition-panel), visibility 0s',
            }
      }
    >
      <div className="panel-history-header">
        <button
          type="button"
          className="btn-new-session"
          onClick={handleNewSession}
          disabled={creating || handoffLocked || !onNewSession}
          title={handoffLocked && !creating ? '当前会话就绪前暂不可新建' : undefined}
        >
          {creating ? <Loader2 size={14} className="spin" /> : <Plus size={14} />}
          {creating ? '创建中…' : '新建会话'}
        </button>
        <div className="panel-history-title">
          历史会话
          <button
            type="button"
            className="history-refresh"
            onClick={() => void refreshSessionList(agent?.sessionType)}
            disabled={loading}
            aria-label="刷新会话列表"
            title="刷新会话列表"
          >
            <RefreshCw size={13} className={loading ? 'animate-spin' : undefined} />
          </button>
        </div>
      </div>
      <div className="panel-history-list">
        {loading && order.length === 0 && (
          <div className="history-empty" role="status">
            <Loader2 size={13} className="animate-spin" />
            加载会话列表…
          </div>
        )}
        {!loading && order.length === 0 && (
          <p className="history-empty">暂无会话，点击上方「新建会话」开始</p>
        )}
        {order.map((sid) => {
          const session = sessions[sid];
          // 兜底：order 理论上仅含本模块会话，此处再按 session_type 过滤，
          // 杜绝跨模块会话残影（“会话串”）。
          if (!session || session.session_type !== agent?.sessionType) return null;
          const ws = wsStatuses[sid];
          // 未落地 = 还在接入流程中：交接等待 → 历史回显（hydrate，WS 尚未
          // 建连）→ WS 建连/重连 → 等后端 rehydrate（此时通道已开但会话未
          // 就绪，状态仍报 connecting）。只看 ws=connecting 会在 hydrate 与
          // 等待 rehydrate 两段掉回灰点，像是没在接入。
          // ready 不算落地：它由 session_ready 帧驱动，那时 status 已是 live
          // （走上面的 live 分支），此处排除仅为兜底。
          const settled =
            ws !== undefined &&
            ws !== 'idle' &&
            ws !== 'connecting' &&
            ws !== 'reconnecting' &&
            ws !== 'ready';
          // 让位释放中：该会话正在被停用（deactivate），不是「接入」，
          // 圆点回归归档灰 —— 黄点只属于真正在接入/创建的会话。
          const releasing = sid in pendingReleases;
          // 等待其它会话释放后接入：当前会话 + 闸门开着 + 自己不在释放中
          const waitingOtherRelease =
            !releasing && sid === currentId && Object.keys(pendingReleases).length > 0;
          const phase: 'live' | 'connecting' | 'creating' | 'idle' =
            session.status === 'creating'
              ? 'creating'
              : session.status === 'live'
                ? 'live'
                : releasing
                  ? 'idle'
                  : (sid === currentId && !creating && (!settled || waitingOtherRelease)) ||
                      ws === 'connecting' ||
                      ws === 'reconnecting'
                    ? 'connecting'
                    : 'idle';
          return (
            <div
              key={sid}
              className={`history-item${sid === currentId ? ' active' : ''}${
                handoffLocked && sid !== currentId ? ' locked' : ''
              }`}
              onClick={() => openSession(sid)}
              onKeyDown={(e) => e.key === 'Enter' && openSession(sid)}
              role="button"
              tabIndex={0}
              aria-current={sid === currentId}
              aria-disabled={handoffLocked && sid !== currentId}
            >
              <div className="history-item-row">
                <StatusDot phase={phase} />
                <div className="history-item-title">
                  {sessionDisplayName(session.title)}
                </div>
                <button
                  type="button"
                  className="history-item-close"
                  aria-label="关闭会话"
                  title="关闭会话"
                  disabled={session.optimistic}
                  onClick={(e) => {
                    e.stopPropagation();
                    if (!session.optimistic) requestClose(sid);
                  }}
                >
                  <X size={12} />
                </button>
              </div>
              <div className="history-item-time">
                {formatRelativeTime(session.last_active_at)} · {session.turn_count} 轮
              </div>
            </div>
          );
        })}
        {hasMore && (
          <button
            type="button"
            onClick={() => void loadMoreSessions(agent?.sessionType)}
            disabled={loadingMore}
            className="history-loadmore"
          >
            {loadingMore ? '加载中…' : '加载更多'}
          </button>
        )}
      </div>
      <div className="panel-history-footer">
        <span
          className="history-footer-identity"
          // 悬停显示「中文名|部门」的完整内容（底部 max-width:60% 触发 ellipsis
          // 会截断，hover 用来补全；不显示 loginName —— 它在侧栏顶 / 顶栏已可
          // 见，重复占位反而挤压完整姓名 / 部门）。
          title={displayName || undefined}
        >
          {displayName || '—'}
        </span>
        <span>共 {total} 个会话</span>
      </div>
      <ConfirmDialog
        open={pendingSid !== null}
        title="关闭会话"
        message="确认关闭该会话？关闭后不可再对话，历史消息与文件仍可查看。"
        confirmLabel="关闭会话"
        onConfirm={confirmClose}
        onCancel={cancelClose}
      />
      {/* live 会话切换 / 新建前的「中止会话」确认（UI 照搬原型） */}
      <SessionLeaveConfirm
        open={pendingLeave !== null}
        onCancel={() => setPendingLeave(null)}
        onConfirm={() => {
          const p = pendingLeave;
          setPendingLeave(null);
          if (!p) return;
          // 本地收尾无条件执行（同 AppHeader：弹窗能弹出即本地 turnActive=true，
          // 不能挂在后端 status 上）；deactivate 仅在容器仍 live 时调用
          if (currentId) {
            useConversationStore.getState().abortActiveTurn(currentId);
            if (agent) {
              // 释放必须走统一入口（闸门 + 串行确认 + in-flight 去重）：
              // 裸调 deactivate 会让新会话 WS 抢跑并撞并发准入（超并发回归）
              void releaseSessionWithGate(currentId, agent.providers.session);
            }
          }
          if (p.kind === 'switch') {
            selectSession(p.sid);
            if (agent) navigate(`${agent.route}/${p.sid}`);
          } else {
            onNewSession?.();
          }
        }}
      />
    </aside>
  );
}
