// 历史会话面板（通用工作台）：服务端权威分页 + 新建会话按钮。
// 呈现层不暴露会话 id / 内部状态：列表项仅展示标题（title ?? 新会话）、
// 相对时间与轮次数 + 状态圆点（live 呼吸绿 / cold 空心灰），
// 重命名 / 关闭作为行内操作（文案不携带 sid），悬停时才显示：
// 重命名经输入对话框（纯元数据，随改随存），关闭经确认对话框。

import { Loader2, Pencil, PanelLeftClose, PanelLeftOpen, Plus, RefreshCw, X } from 'lucide-react';
import { useEffect, useState } from 'react';
import type { PointerEvent as ReactPointerEvent } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { ConfirmDialog } from '../../components/Common/ConfirmDialog';
import { SessionLeaveConfirm } from '../../components/Common/SessionLeaveConfirm';
import { UsedUserCount } from '../../components/Common/UsedUserCount';
import { loadMoreSessions, refreshSessionList } from '../../hooks/useSessionList';
import { useCloseSession } from '../../hooks/useCloseSession';
import { useRenameSession } from '../../hooks/useRenameSession';
import { RenameSessionDialog } from './RenameSessionDialog';
import { getBusyOccupant } from '../../api/sessions';
import type { SessionOccupant } from '../../api/sessions';
import { useAuthStore } from '../../store/authStore';
import { useConversationStore } from '../../store/conversationStore';
import { getAgentByRoute, getAgentBySessionType } from '../../platform/registry';
import { releaseExternalOccupant, releaseSessionWithGate } from '../../platform/sessionRelease';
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
  /** 点击「新建会话」创建；未提供时按钮禁用。参数 `authorizeInterrupt=true`
   *  表示用户已在「确认中止会话」弹窗授权中断本模块正在生成中的会话。 */
  onNewSession?: (authorizeInterrupt?: boolean) => void;
  /** 创建会话进行中（按钮 loading）。 */
  creating?: boolean;
  /** 收起面板（产物预览展开时）：宽度归零让位给对话区，关闭预览后恢复。 */
  collapsed?: boolean;
  /** 手动折叠（区别于 preview 自动收起）时显示折叠展开条（rail），提供重新展开入口。 */
  showRail?: boolean;
  /** 折叠 / 展开切换（头部收起按钮与展开条按钮共用）。 */
  onToggleCollapsed?: () => void;
}

/** 会话栏宽度约束：默认宽度即调节下限（只能向更宽调），上限 420。
 * 原默认宽度 264 即最小值 —— 会话栏默认展示宽度，拖拽只允许加宽。 */
const HISTORY_WIDTH_MIN = 264;
const HISTORY_WIDTH_MAX = 420;
const HISTORY_WIDTH_DEFAULT = HISTORY_WIDTH_MIN;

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
  showRail = false,
  onToggleCollapsed,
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
  const {
    pendingSid: renameSid,
    requestRename,
    confirmRename,
    cancelRename,
  } = useRenameSession();
  // 接入/释放判定数据源：WS 状态表 + 交接闸门的释放中会话表
  const wsStatuses = useWsStore((s) => s.status);
  const pendingReleases = useSessionHandoffStore((s) => s.pending);

  // ── 会话栏宽度：纯界面局部状态（仅影响当前会话界面）──
  // 不持久化、不跨会话残留：切换会话即恢复默认宽度（下方 currentId effect），
  // 刷新页面 / 换用户自然回到默认。宽度以内联 style 驱动（覆盖 CSS 固定值，
  // 媒体查询不再干预，见 sessionHistory.css）。
  const [panelWidth, setPanelWidth] = useState<number>(HISTORY_WIDTH_DEFAULT);
  // 拖拽中：禁用 width 过渡动画（transition 会让拖拽明显滞后），结束后恢复
  const [resizing, setResizing] = useState(false);
  // 切换会话 → 恢复默认宽度：一次拖拽调节只影响进入时的那个会话界面
  useEffect(() => {
    setPanelWidth(HISTORY_WIDTH_DEFAULT);
  }, [currentId]);

  /** 宽度拖拽：window 级 move/up 监听，移出面板不丢事件；期间全页禁选文本。 */
  const startResize = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (collapsed) return;
    e.preventDefault();
    const startX = e.clientX;
    const startW = panelWidth;
    setResizing(true);
    document.body.classList.add('history-resizing');
    const onMove = (ev: PointerEvent) => {
      const w = Math.min(
        HISTORY_WIDTH_MAX,
        Math.max(HISTORY_WIDTH_MIN, startW + ev.clientX - startX),
      );
      setPanelWidth(w);
    };
    const onUp = () => {
      setResizing(false);
      document.body.classList.remove('history-resizing');
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
  };

  // ── 离开守卫：当前会话正在生成（轮次执行中）时，切换 / 新建需先确认「中止会话」──
  // 空闲会话直接切换不打扰；确认后执行原动作（切走即释放容器，执行中任务被中断）。
  const [pendingLeave, setPendingLeave] = useState<
    { kind: 'switch'; sid: string; occupant?: SessionOccupant } | { kind: 'new' } | null
  >(null);
  const isGenerating = useConversationStore((s) =>
    currentId ? (s.conversations[currentId]?.turnActive ?? false) : false,
  );
  // 后端全局 busy 判据（跨标签页）：本页 turnActive 只反映本 tab，漏掉
  // 「他页正在生成本页选中的会话」与「本页停在 StartView、同模块另有会话在
  // 生成」两种情况 —— 那会让新建/切换不弹确认、直接撞并发槽位并弹出
  // 「释放中」toast。改用 busy 让确认弹窗先征询是否中断。
  const currentBusy = !!currentId && (sessions[currentId]?.busy ?? false);
  const moduleBusy = Object.values(sessions).some(
    (s) => s.session_type === agent?.sessionType && !s.read_only && s.busy,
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
  const openSession = async (sid: string) => {
    // 乐观占位（创建中）：仅是列表反馈，不可进入
    if (useSessionStore.getState().sessions[sid]?.optimistic) return;
    // 交接锁定（创建中 / 释放中 / 当前会话接入未就绪）：样式只挡住了鼠标
    // （.history-item.locked 的 pointer-events: none），键盘 Enter 仍会走到
    // 这里 —— 必须在此同样拦下，否则切换会绕过串行闸门，与正在进行的释放 /
    // 创建踩踏（超并发回归）。当前会话自身不受限（无操作）。
    if (handoffLocked && sid !== currentId) return;
    if (sid === currentId) {
      selectSession(sid);
      if (agent) navigate(`${agent.route}/${sid}`);
      return;
    }
    // ①切走自己正在生成的会话：本地 turnActive/busy 即时判据（免一次网络往返），
    // 占用者即当前会话，确认时对 currentId 强制让位。
    if (isGenerating || currentBusy) {
      setPendingLeave({ kind: 'switch', sid });
      return;
    }
    // ②当前会话空闲：占用者可能是本模块另一会话、也可能是「其他模块」（平台主
    // 前端承载的 drawio/video）的会话——tenant_max_concurrent=1 按登录名全局计、
    // 跨模块，本模块列表看不到。走后端权威预检，命中则弹「另一模块会话正在生成」。
    let occupant: SessionOccupant | null = null;
    try {
      occupant = await getBusyOccupant(sid);
    } catch {
      occupant = null; // 预检失败不阻断切换：交给建连准入与自愈兜底
    }
    if (occupant) {
      setPendingLeave({ kind: 'switch', sid, occupant });
      return;
    }
    selectSession(sid);
    if (agent) navigate(`${agent.route}/${sid}`);
  };

  const handleNewSession = () => {
    if (isGenerating || moduleBusy) {
      setPendingLeave({ kind: 'new' });
      return;
    }
    onNewSession?.();
  };

  // 切换确认弹窗正文：预检命中占用者时，按其所属模块给出「另一模块/本模块会话
  // 正在生成」的针对性提示；无占用者（切走自己生成中的会话）用默认文案。
  const switchOccupant = pendingLeave?.kind === 'switch' ? pendingLeave.occupant : undefined;
  const leaveMessage = switchOccupant ? (
    (() => {
      const occAgent = getAgentBySessionType(switchOccupant.session_type);
      const crossModule = occAgent?.sessionType !== agent?.sessionType;
      const moduleLabel = occAgent?.spaceTabLabel ?? occAgent?.title ?? '其他';
      const where = crossModule ? `「${moduleLabel}」模块` : '本模块';
      const titleHint = switchOccupant.title ? `「${switchOccupant.title}」` : '';
      return (
        <>
          {where}有会话{titleHint}
          <span className="slc-highlight">正在生成中</span>
          ，继续将中止该会话（任务中断，可稍后恢复）。
          <br />
          是否继续切换？
        </>
      );
    })()
  ) : undefined;

  return (
    <>
      <aside
        className="panel-history"
        aria-label="历史会话"
        // 收起时宽度归零，把空间让给对话区（panel-chat 为 flex:1，自然左移贴边）。
        //
        // 内联 style 而非工具类的原因：demo.css 在 index.css 中于 Tailwind 之后
        // import，同为单类选择器时后者胜出，.panel-history 的固定宽度会覆盖
        // 任何 Tailwind 宽度类。展开态宽度由拖拽调节值（panelWidth）内联驱动，
        // 不再走 demo.css 的响应式断点（媒体查询会被内联宽度整体覆盖）。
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
                width: panelWidth,
                minWidth: panelWidth,
                visibility: 'visible',
                // 拖拽中关掉过渡：transition 会让宽度动画滞后，表现为拖不动
                transition: resizing
                  ? 'none'
                  : 'width var(--transition-panel), min-width var(--transition-panel), border-width var(--transition-panel), opacity var(--transition-panel), visibility 0s',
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
            <button
              type="button"
              className="history-collapse"
              onClick={onToggleCollapsed}
              aria-label="收起会话栏"
              title="收起会话栏"
            >
              <PanelLeftClose size={13} />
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
                onClick={() => {
                  void openSession(sid);
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') void openSession(sid);
                }}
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
                    className="history-item-rename"
                    aria-label="重命名会话"
                    title="重命名会话"
                    disabled={session.optimistic}
                    onClick={(e) => {
                      e.stopPropagation();
                      if (!session.optimistic) requestRename(sid);
                    }}
                  >
                    <Pencil size={12} />
                  </button>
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
                  {session.busy && (
                    <span
                      className="history-item-busy"
                      title="该会话正在生成中；关闭页面后仍会在后台继续"
                    >
                      生成中
                    </span>
                  )}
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
        <UsedUserCount variant="history" />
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
        {/* 宽度拖拽手柄：右缘竖条，拖拽时对话区（flex:1）自动让位 */}
        {!collapsed && (
          <div
            className="history-resizer"
            role="separator"
            aria-orientation="vertical"
            aria-label="拖拽调整会话栏宽度"
            aria-valuenow={panelWidth}
            aria-valuemin={HISTORY_WIDTH_MIN}
            aria-valuemax={HISTORY_WIDTH_MAX}
            title="拖拽调整宽度"
            onPointerDown={startResize}
          />
        )}
        <ConfirmDialog
          open={pendingSid !== null}
          title="关闭会话"
          message="确认关闭该会话？关闭后不可再对话，历史消息与文件仍可查看。"
          confirmLabel="关闭会话"
          onConfirm={confirmClose}
          onCancel={cancelClose}
        />
        {/* 重命名输入对话框：初值取会话持久化的自定义标题（未重命名则为空串，
            不预填展示用的首轮 prompt —— 避免误把派生标题「钉」成自定义标题）。 */}
        <RenameSessionDialog
          open={renameSid !== null}
          initialTitle={(renameSid ? sessions[renameSid]?.title : '') ?? ''}
          onConfirm={confirmRename}
          onCancel={cancelRename}
        />
        {/* live 会话切换 / 新建前的「中止会话」确认（UI 照搬原型） */}
        <SessionLeaveConfirm
          open={pendingLeave !== null}
          message={leaveMessage}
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
                // 裸调 deactivate 会让新会话 WS 抢跑并撞并发准入（超并发回归）。
                // 本页确认弹窗=用户主动切走自己的会话，force=true 授权中断生成中的轮次。
                void releaseSessionWithGate(currentId, agent.providers.session, { force: true });
              }
            }
            if (p.kind === 'switch') {
              // 预检命中的占用者（本模块另一会话或「其他模块」会话）：经授权强制
              // 让位。走跨模块专用入口（不依赖本模块 store 存在性），deactivate 按
              // sid + login 归属隔离，只中断该用户名下会话容器，绝不影响其他用户。
              if (p.occupant && agent) {
                void releaseExternalOccupant(p.occupant.session_id, agent.providers.session, {
                  refreshSessionType: agent.sessionType,
                });
              }
              selectSession(p.sid);
              if (agent) navigate(`${agent.route}/${p.sid}`);
            } else {
              // 经确认弹窗授权：允许中断本模块正在生成中的会话（含他页驱动）
              onNewSession?.(true);
            }
          }}
        />
      </aside>
      {/* 手动折叠后的展开条：宽度动画与主面板同步（preview 自动收起时 showRail=false，
          不显示 —— 关闭预览由 chat 区头部按钮负责，无需此入口）。
          aside 宽度归零后本元素是 flex 容器的首个子项，自然贴左，提供唯一展开入口。 */}
      <div
        className="panel-history-rail"
        style={
          showRail
            ? {
                width: 32,
                borderRightWidth: 1, // 与 .panel-history-rail 的默认 border 对齐，参与过渡动画
                opacity: 1,
                visibility: 'visible',
                transition:
                  'width var(--transition-panel), border-width var(--transition-panel), opacity var(--transition-panel), visibility 0s',
              }
            : {
                width: 0,
                borderRightWidth: 0, // 归零去掉 1px 竖线残留（border 不受 overflow 裁剪）
                opacity: 0,
                visibility: 'hidden',
                transition:
                  'width var(--transition-panel), border-width var(--transition-panel), opacity var(--transition-panel), visibility 0s linear 0.35s',
              }
        }
      >
        <button
          type="button"
          className="history-rail-open"
          onClick={onToggleCollapsed}
          title="展开会话栏"
          aria-label="展开会话栏"
        >
          <PanelLeftOpen size={15} />
        </button>
      </div>
    </>
  );
}