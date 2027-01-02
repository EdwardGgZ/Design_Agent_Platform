// 通用模块工作台（三技能共用，重写自 video 模块页）：
// 编排逻辑保持三步严格串行（hydrateHistory → setLastTurnIndex → WS 建连），
// 呈现层完全由 AgentRegistry 描述符派生：
// - 左侧 SessionHistory（新建按钮 + 标题，不暴露 id/status）
// - 中栏 chat-header（模块名）+ ChatView（terminal 模式不在前端开放）
// - 右栏 ArtifactPreview（按 artifactMediaTypes 渲染 video/html/svg）
// 无会话时展示 StartView（hero + 示例提示词 + 首条消息即建会话）。

import { Loader2 } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { errorStatus, extractErrorCode, extractErrorDetail, mapCreateError } from '../../api/client';
import { getSession, uploadSessionFile } from '../../api/sessions';
import { recordModuleAccess } from '../../api/stats';
import { ChatView } from '../../components/Chat/ChatView';
import { PolicySelector } from '../../components/Chat/PolicySelector';
import { SessionLeaveConfirm } from '../../components/Common/SessionLeaveConfirm';
import { useConversation } from '../../hooks/useConversation';
import { requestSessionListRefresh, useSessionList } from '../../hooks/useSessionList';
import { useTurnHistory } from '../../hooks/useTurnHistory';
import { getAgentByRoute, stripBasePath } from '../../platform/registry';
import { isReleasing, releaseSessionWithGate } from '../../platform/sessionRelease';
import type { AgentDescriptor, SessionSummary } from '../../platform/types';
import { useConversationStore } from '../../store/conversationStore';
import { useSessionHandoffStore } from '../../store/sessionHandoffStore';
import type { UploadDocResponse } from '../../types/api';
import { useSessionStore } from '../../store/sessionStore';
import { useUiStore } from '../../store/uiStore';
import { useWsStore } from '../../store/wsStore';
import type { GenerationMode, PermissionPolicy, Session, SessionStatus, SessionType } from '../../types/session';
import { canResumeSession, GENERATION_MODE_LABELS, isReadonlySession } from '../../types/session';
import type { WsStatus } from '../../types/ws';
import { MonitorIcon } from '../../shared/icons';
import {
  CONCURRENCY_BUSY_MESSAGE,
  CREATE_RETRY_DELAY_MS,
  WAKEUP_SLOW_HINT_MS,
} from '../../utils/constants';
import { modelSwitchCommand } from '../../utils/model';
import type { PendingUpload, UploadRole } from '../../utils/model';
import { PersonSceneVideoView } from '../person-scene/PersonSceneVideoView';
import { ArtifactPreview } from './ArtifactPreview';
import { DocChip, EDIT_DOC_UPLOAD_TIP_LINES, SOURCE_UPLOAD_TIP_LINES, UploadButton, removeUploadedDoc } from './DocChips';
import { ModelSelector } from './ModelSelector';
import { SessionHistory } from './SessionHistory';
import { StartView } from './StartView';
import { GenerationModeSelector } from './GenerationModeSelector';
import { extractArtifactTurns, resolveActiveTurn } from './artifactTurns';

/** 终态提示文案：closed 仅可回看历史。 */
const TERMINAL_NOTICE: Partial<Record<SessionStatus, string>> = {
  closed: '会话已关闭，不可再对话；历史消息与文件仍可回看',
};

/**
 * 连接终态提示（可重试）：这些状态下 WS 不会再自动就绪，提交会走 REST 兜底
 * 并被后端 409 拒绝（会话未在本节点 live）—— 必须由用户显式重试，
 * 不能再用「提交消息将自动唤醒」误导（该语义仅 evicted 成立，见 ChatView）。
 */
const RETRYABLE_WS_NOTICE: Partial<Record<WsStatus, string>> = {
  failed: '会话连接不可用',
  quota_exceeded: '并发配额已满，暂时无法接入会话',
  rate_limited: '连接被限流，稍后自动重试',
};

/** 功能性生命周期提示（不展示内部状态值，只说明当前可交互性）。
 * creating 态不再单独提示 —— 等待容器时间归入「模型思考」气泡（ChatView 呈现）。
 *
 * cold 不在此提示：切入会话即自动以 resume 唤醒（WakeupNotice 呈现唤醒进度），
 * 无需用户提交消息触发；evicted 由 ChatView 专属提示条承担，此处不重复。 */
function LifecycleNotice({
  session,
  wsStatus,
  onRetry,
}: {
  session: Session;
  wsStatus: WsStatus;
  onRetry: () => void;
}) {
  const retryable = RETRYABLE_WS_NOTICE[wsStatus];
  if (retryable) {
    return (
      <div
        className="text-warn flex items-center justify-center gap-2 px-4 py-2 text-xs"
        role="status"
      >
        <span>{retryable}</span>
        <button type="button" className="chat-hint-retry" onClick={onRetry}>
          重试
        </button>
      </div>
    );
  }
  const notice = TERMINAL_NOTICE[session.status];
  if (notice) {
    return (
      /* 终态提示与冷却/唤醒提示同排居中，保持顶部提示区视觉一致 */
      <div
        className="text-muted bg-raised flex items-center justify-center px-4 py-2 text-xs"
        role="status"
      >
        {notice}
      </div>
    );
  }
  // 兜底：非终态但不可恢复（resumable=false）——无 WS 可建且提交必被拒，
  // 明确告知，避免界面「看不出问题却发不出消息」。
  if (!canResumeSession(session)) {
    return (
      <div
        className="text-muted bg-raised flex items-center justify-center px-4 py-2 text-xs"
        role="status"
      >
        会话不可恢复，仅可查看历史消息
      </div>
    );
  }
  return null;
}

/** 唤醒等待提示条：30s 未就绪追加排队提示。 */
function WakeupNotice({ status }: { status: SessionStatus }) {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const timer = window.setTimeout(() => setSlow(true), WAKEUP_SLOW_HINT_MS);
    return () => window.clearTimeout(timer);
  }, []);
  const text =
    status === 'cold'
      ? '正在尝试恢复会话，可能需要数十秒…'
      : '正在唤醒会话，可能需要数十秒）…';
  return (
    /* 与冷却提示一致：内容在对话区宽度内水平居中 */
    <div
      className="text-warn flex items-center justify-center gap-2 px-4 py-2 text-xs"
      role="status"
    >
      <Loader2 size={13} className="animate-spin" />
      {text}
      {slow && <span className="text-muted">仍在排队/冷启动中，请耐心等待</span>}
    </div>
  );
}

/** 交接等待提示条：旧会话释放确认前，本会话不建连（避免撞后端并发准入）。 */
function HandoffNotice() {
  return (
    <div
      className="text-muted bg-raised flex items-center justify-center gap-2 px-4 py-2 text-xs"
      role="status"
    >
      <Loader2 size={13} className="animate-spin" />
      正在释放上一个会话，完成后自动连接…
    </div>
  );
}

/** 稳定空引用（避免 selector 每次返回新数组导致重渲染循环）。 */
const EMPTY_DOCS: UploadDocResponse[] = [];
/** 稳定空引用（savedTurns selector 默认值，避免每帧新数组）。 */
const EMPTY_SAVED_TURNS: number[] = [];

/** 已上传需求文档附件区（输入框顶部，输入文本上方）。
 *  卡片渲染与上传/删除逻辑统一在 DocChips 组件中，与 StartView 暂存文件共用。 */
function UploadedDocsBar({ sid }: { sid: string }) {
  const uploadedDocs = useConversationStore((s) =>
    sid ? (s.conversations[sid]?.uploadedDocs ?? EMPTY_DOCS) : EMPTY_DOCS,
  );
  if (uploadedDocs.length === 0) return null;
  return (
    <div
      // 附件区相对输入框卡片的空隙用 margin（不贴卡片上/左/右边缘）：
      //   上 12px、下 4px、左右 16px（与输入文字左缘对齐；
      //   输入文字自身带 14px 顶部 padding，总空隙约 18px）
      className="flex flex-wrap gap-2"
      role="list"
      aria-label="已上传需求文件"
      style={{ margin: '12px 16px 4px' }}
    >
      <style>{`@keyframes oh-chip-in{from{opacity:0;transform:translateY(-6px) scale(.96)}to{opacity:1;transform:translateY(0) scale(1)}}`}</style>
      {uploadedDocs.map((doc) => (
        <DocChip
          key={doc.path}
          filename={doc.filename}
          size={doc.size}
          path={doc.path}
          onDelete={() => void removeUploadedDoc(sid, doc)}
        />
      ))}
    </div>
  );
}

export function ModuleWorkspacePage() {
  const currentId = useSessionStore((s) => s.currentId);
  // 建会话注入的是「新建会话默认模型」（持久化偏好），而非下拉当前显示值 ——
  // 后者在会话内等于该会话的实际模型，不能拿来建新会话。
  const modelOptions = useUiStore((s) => s.modelOptions);
  const executionPolicy = useUiStore((s) => s.executionPolicy);
  const generationMode = useUiStore((s) => s.generationMode);
  // 文生视频模块内视图（「人物场景视频」仅该模块有，见下方条件早返回）
  const videoViewMode = useUiStore((s) => s.videoViewMode);
  const location = useLocation();
  const navigate = useNavigate();
  const agent = getAgentByRoute(location.pathname) as AgentDescriptor | undefined;
  // 防御：选中会话与本模块类型不匹配（跨模块残留 / 直链其他模块会话）时
  // 视为无会话，避免把其他模块的会话渲染进当前模块（“会话串”）。
  const session = useSessionStore((s) =>
    s.currentId && s.sessions[s.currentId]?.session_type === agent?.sessionType
      ? s.sessions[s.currentId]
      : undefined,
  );
  const sessionProvider = agent?.providers.session;
  const sessionType = (agent?.sessionType ?? 'design-taste-frontend') as SessionType;
  const mediaType = agent?.artifactMediaTypes[0] ?? 'video/mp4';
  const capabilities = agent?.capabilities;
  // 编辑专区渲染两个上传按钮（页面 / 资料）：uploadRole=source 是它的标记。
  const uploadRole: UploadRole = agent?.uploadRole ?? 'requirement';
  const isEditSpace = uploadRole === 'source';
  // 列表刷新触发器（认证成功 + 能力域切换 + window focus 节流），仅拉取本域会话
  useSessionList(agent?.sessionType);

  // 模块访问埋点（分模块使用统计）：进入模块（组件挂载）即上报一次，
  // 依赖 agent.sessionType —— 模块切换会重新挂载组件恰好 +1，同模块内切会话不触发。
  // fire-and-forget：上报失败静默，不阻塞导航与页面渲染。
  useEffect(() => {
    if (!agent?.sessionType) return;
    void recordModuleAccess(agent.sessionType).catch(() => {});
  }, [agent?.sessionType]);

  // URL 是选中会话的唯一真相：/ui → 新建页（StartView，不恢复历史选中）；/ui/:sid → 指定会话
  const sidFromUrl = useMemo(() => {
    if (!agent) return null;
    const path = stripBasePath(location.pathname);
    if (path === agent.route) return null;
    if (path.startsWith(`${agent.route}/`)) return path.slice(agent.route.length + 1) || null;
    return null;
  }, [location.pathname, agent]);
  useEffect(() => {
    const { currentId, selectSession } = useSessionStore.getState();
    if (sidFromUrl) {
      if (currentId !== sidFromUrl) selectSession(sidFromUrl);
    } else if (currentId) {
      selectSession(null);
    }
  }, [sidFromUrl]);

  // ── 退出会话默认释放（归还容器，方便其他用户排队进入）──
  // 触发时机：切换到其他会话 / 返回 StartView / 切换模块 / 返回主页（组件卸载）。
  // 切走即释放：执行中的轮次由后端 deactivate 按「主动中断」语义终止
  // （INTERRUPTED + recovered_context 落库，恢复会话时自动续接上下文），
  // 容器随即归还；不再让任务在后台继续占用容器。
  const prevSidRef = useRef<string | null>(null);
  const providerRef = useRef(sessionProvider);
  useEffect(() => {
    providerRef.current = sessionProvider;
  }, [sessionProvider]);

  /**
   * 释放会话（薄封装）：闸门 + 串行确认 + in-flight 去重的完整实现在
   * platform/sessionRelease.ts::releaseSessionWithGate —— 供本组件、
   * SessionHistory / AppHeader 的离开确认弹窗等所有释放点共用，保证
   * 任何调用点都不会绕过闸门或重复发出 deactivate。
   */
  const releaseSessionIfIdle = useCallback((sid: string, force = false): Promise<void> => {
    const provider = providerRef.current;
    if (!provider) return Promise.resolve();
    return releaseSessionWithGate(sid, provider, { force });
  }, []);

  // 切走即释放 + 切入即同步：currentId A → B 时释放 A，并立即拉取服务端
  // 权威状态 —— B 若已 live 则绿标当场点亮，不必等 session_ready 帧。
  useEffect(() => {
    const prev = prevSidRef.current;
    prevSidRef.current = currentId;
    if (prev && prev !== currentId) void releaseSessionIfIdle(prev);
    if (currentId) requestSessionListRefresh(agent?.sessionType);
  }, [currentId, releaseSessionIfIdle, agent?.sessionType]);

  // 返回主页 / 切换模块（组件卸载）时释放当前 live 会话。
  // 延迟 0ms 防误杀：StrictMode 开发态双挂载（mount→unmount→mount）时，
  // 重挂载的 effect body 会清掉卸载期挂起的定时器，避免刚进入页面即释放。
  // 闸门同步开启（不等 0ms）：跨模块切换时新模块的 WS 不会抢在释放前建连。
  const unmountTimerRef = useRef<number | null>(null);
  const pendingReleaseSidRef = useRef<string | null>(null);
  useEffect(() => {
    if (unmountTimerRef.current != null) window.clearTimeout(unmountTimerRef.current);
    unmountTimerRef.current = null;
    // 重挂载：撤销挂起的释放并立即开闸（StrictMode 双挂载 / 快速往返）
    const cancelled = pendingReleaseSidRef.current;
    if (cancelled) {
      pendingReleaseSidRef.current = null;
      useSessionHandoffStore.getState().end(cancelled);
    }
    return () => {
      if (unmountTimerRef.current != null) window.clearTimeout(unmountTimerRef.current);
      const sid = prevSidRef.current;
      if (!sid) {
        unmountTimerRef.current = null;
        return;
      }
      const s = useSessionStore.getState().sessions[sid];
      if (s && s.status === 'live' && !s.read_only && !isReleasing(sid)) {
        useSessionHandoffStore.getState().begin(sid);
        pendingReleaseSidRef.current = sid;
      }
      unmountTimerRef.current = window.setTimeout(() => {
        unmountTimerRef.current = null;
        pendingReleaseSidRef.current = null;
        void releaseSessionIfIdle(sid);
      }, 0);
    };
  }, [releaseSessionIfIdle]);

  // 首条消息即建会话：创建中态 + 待提交文本（创建成功后自动提交第一条消息）
  // 待提交文本绑定创建出的 sid：历史/WS 未就绪时保留，就绪后自动提交；切会话则丢弃
  const [creating, setCreating] = useState(false);
  /**
   * 新建态双写：本地 state 管 UI（按钮「创建中…」与占位），交接闸门 store 管
   * 建连门控。新建会话期间禁止任何会话自动建连 —— 旧会话若在释放完成后被
   * useWebSocket 的 effect 重新建连（cold + resume → 后端 re-arm），会把刚
   * 让出的并发槽位抢回去，随后的创建请求就撞后端并发准入（误报超并发）。
   */
  const setCreatingAll = useCallback((value: boolean) => {
    setCreating(value);
    useSessionHandoffStore.getState().setCreating(value);
  }, []);
  const [pendingFirst, setPendingFirst] = useState<{ sid: string; text: string } | null>(null);

  // 三步严格串行：hydrated 后才建 WS 连接
  const history = useTurnHistory(session ? currentId : null);
  const conversation = useConversation(session && history.hydrated ? currentId : null);

  // 已收藏产物的轮次索引（个人空间收藏标记；来源后端轮次 saved_at）。
  // history.hydrated 前会话状态尚为空（savedTurns=[]），hydrate 后由 store
  // 一次性填充 —— 收藏按钮随之点亮，无需额外请求。
  const savedTurns = useConversationStore((s) =>
    currentId ? (s.conversations[currentId]?.savedTurns ?? EMPTY_SAVED_TURNS) : EMPTY_SAVED_TURNS,
  );

  // 首条消息创建会话成功后，等 WS 就绪（ready）再提交（方案 A）：让首条消息走 WS
  // 流式通道（实时流式 + 可中断），不落入 useConversation 的 REST 阻塞兜底——
  // 该兜底通道非流式（等整轮跑完一次性落盘）且无中断入口（interrupt 静默失败）。
  // - conversation 尚为 null（历史未 hydrate）或 WS 未就绪：保留待提交文本继续等待
  // - 用户已切走该会话：丢弃（sid 守卫）
  // - WS 终态失败（无法再就绪）：丢弃并提示，防永久悬挂
  // - evicted：新建会话不会出现，保留提交（ws.submit 内部走暂存 + 唤醒语义）
  // 防重入：zustand 同步订阅通知会打断 React 批处理（setPendingFirst(null) 延迟
  // 生效），若无对象同一性守卫，effect 将随 conversation 引用变化反复重入、
  // 无限重复提交（Maximum update depth exceeded 崩溃根因）。
  const pendingFirstRef = useRef<{ sid: string; text: string } | null>(null);
  /**
   * StartView 暂存文档的上传 Promise（按 sid）：首条消息提交前必须等它落地。
   *
   * 上传请求体大（FastAPI 要先收完 multipart body 才执行 live.busy 检查），
   * 而首条消息只是一条 WS 消息、后端会立刻开始轮次并置 busy —— 抢跑会让
   * 上传恒被 409「当前正在处理对话轮次」拒绝（首页上传必失败），且 submit
   * 注入的 files 路径尚未落盘、Agent 解析不到。
   */
  const pendingUploadsRef = useRef<Map<string, Promise<void>>>(new Map());
  /** 最新的 submit 方法（await 上传后调用，避免闭包捕获过期 conversation）。 */
  const submitRef = useRef<(text: string) => void>(() => {});
  useEffect(() => {
    if (!pendingFirst || !currentId) return;
    if (pendingFirst.sid !== currentId) {
      setPendingFirst(null);
      return;
    }
    if (!conversation) return;
    const wsStatus = conversation.ws.status;
    // WS 终态失败：不再会就绪，丢弃待提交文本。closed 为用户主动关闭（确认弹窗
    // 已有反馈），静默丢弃；其余异常态补一条系统消息说明消息未发出。
    if (
      wsStatus === 'failed' ||
      wsStatus === 'auth_failed' ||
      wsStatus === 'session_closed' ||
      wsStatus === 'session_not_found' ||
      wsStatus === 'rate_limited' ||
      wsStatus === 'quota_exceeded'
    ) {
      pendingFirstRef.current = null;
      setPendingFirst(null);
      useConversationStore
        .getState()
        .addSystemMessage(currentId, 'error', '会话连接失败，消息未发送，请重新输入');
      return;
    }
    if (wsStatus === 'closed') {
      pendingFirstRef.current = null;
      setPendingFirst(null);
      return;
    }
    // WS 未就绪（idle/connecting/reconnecting）：保留待提交文本，状态翻转后重入本 effect
    if (wsStatus !== 'ready' && wsStatus !== 'evicted') return;
    if (pendingFirstRef.current === pendingFirst) return;
    pendingFirstRef.current = pendingFirst;
    setPendingFirst(null);
    const text = pendingFirst.text;
    const uploads = pendingUploadsRef.current.get(pendingFirst.sid);
    if (uploads) {
      // 等暂存文档上传落地再提交（顺序化）：既避免撞上后端「轮次执行中」的
      // 409，也保证 submit 注入的 files 路径已真实存在。上传内部已自行兜底
      // 失败（catch 后提示），Promise 恒 resolve，不会卡住首条消息。
      useConversationStore
        .getState()
        .addSystemMessage(pendingFirst.sid, 'info', '正在上传文件，完成后自动发送消息…');
      void uploads.then(() => {
        // 等待期间用户已切走该会话：不再补发（与 pendingFirst 的 sid 守卫一致）
        if (useSessionStore.getState().currentId !== pendingFirst.sid) return;
        submitRef.current(text);
      });
      return;
    }
    conversation.submit(text);
  }, [pendingFirst, currentId, conversation]);

  // submit 的最新引用（上面的顺序化提交在 await 之后调用）
  useEffect(() => {
    submitRef.current = (text: string) => conversation?.submit(text);
  }, [conversation]);

  // StartView 阶段（尚无会话、无 sid）暂存的附件：会话创建后统一上传，
  // 随首条消息一起注入 Agent。带上 role —— 两个按钮各自的语义要一路保留，
  // 不能等到补传时再按扩展名猜。
  const [pendingFiles, setPendingFiles] = useState<PendingUpload[]>([]);
  // 新建撞「全局并发槽位被生成中会话占用」（可能他模块/他前端）时待用户
  // 确认中止：确认后带 force 重试新建。重试必须沿用本次的建会话意图
  //（模式覆盖 / 待替换的旧空会话），否则确认后会按默认模式建出一个会话。
  const [pendingCreateConfirm, setPendingCreateConfirm] = useState(false);
  const pendingCreateRetryRef = useRef<{
    modeOverride?: GenerationMode;
    replacedSessionId?: string;
  }>({});
  const addPendingFile = useCallback((file: File, role: UploadRole) => {
    setPendingFiles((prev) => [...prev, { file, role }]);
  }, []);
  const removePendingFile = useCallback((index: number) => {
    setPendingFiles((prev) => prev.filter((_, i) => i !== index));
  }, []);

  /** 创建会话（带当前所选模型 + 执行策略）并跳转；失败时 F4 映射为横幅就地提示。
   *
   *  modeOverride / replacedSessionId 供「0 轮会话切换生成模式」使用：
   *  会话的生成模式在创建时已拼进模型启动参数、会话内不可改，切换只能重建，
   *  故用新模式建好新会话后再清掉旧空壳（旧会话 0 轮，无任何内容损失）。 */
  const createSession = async (opts?: {
    authorizeInterrupt?: boolean;
    modeOverride?: GenerationMode;
    replacedSessionId?: string;
  }): Promise<boolean> => {
    if (creating || !sessionProvider || !agent) return false;
    // 经「确认中止会话」授权：新建前可强制中断本模块正在生成中的
    // 会话（含他页驱动）；未授权时仅中断本页自己的会话，他页生成中的会话跳过。
    const authorize = opts?.authorizeInterrupt === true;
    const mode: GenerationMode =
      opts?.modeOverride ??
      (sessionType === 'design-taste-frontend' ? generationMode : 'default');
    // 置 true 表示本次因「全局槽位被生成中会话占用」已弹确认征询用户：
    // 外层 catch 据此不再叠加错误横幅（确认后会自动 force 重试）。
    let conflict = false;
    setCreatingAll(true);
    // 乐观占位：点击即在列表顶部出现「新会话」（琥珀点「正在创建…」），
    // 创建落地后替换为真实会话、失败即移除。resumable=false 确保占位即使
    // 被选中也不会触发 WS 建连；同时避免黄点错闪在旧会话上。
    const optimisticId = `optimistic-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    const nowIso = new Date().toISOString();
    useSessionStore.getState().addSession({
      session_id: optimisticId,
      status: 'creating',
      session_type: sessionType,
      generation_mode: mode,
      turn_count: 0,
      created_at: nowIso,
      last_active_at: nowIso,
      title: '新会话',
      resumable: false,
      read_only: false,
      optimistic: true,
    });
    try {
      // 新建自动让位（tenant_max_concurrent=1）：旧 live 会话占位会让创建
      // 被 429 拒绝（后端拒的是「并发槽位」，不是「会话」）。新建即表达切换
      // 意图 —— deactivate 将快照存 MinIO（COLD，可随时恢复），无数据丢失。
      // 配额按用户全局计（不限模块类型）；此处为最优路径，store 状态过期时
      // 由后端 yield_for_login 兜底（创建端点 429 前让位重试一次）。
      // 注意：只让位「本模块」的会话。其他模块仍在执行/占位的会话不属于本次
      // “新建即切换”意图，不在此停用（否则会出现跨模块“会话串”——如 UI 设计
      // 执行中，进视频模块新建会话把 UI 会话杀掉）。
      //
      // 让位范围**不能**按 status === 'live' 过滤：切走 /「中断当前会话」确认
      // 弹窗会先乐观把旧会话打成 cold（platform/sessionRelease.ts），而它恰恰
      // 是「槽位还没归还、正在释放」的那一个 —— 漏掉它就等于让 create 抢跑，
      // 直接撞后端并发准入（用户只有一个会话却被告知「并发已达上限」）。
      const store0 = useSessionStore.getState();
      const originCurrentId = store0.currentId;
      /**
       * 本域可能仍占用槽位的会话 → 释放 Promise。
       * 多标签页保护：只中断「本页自己的会话」（originCurrentId）；其他会话若
       * 本地标为 busy（正被另一标签页驱动生成）则跳过，不强杀 —— 未强制时后端
       * deactivate 对生成中的会话也会回 409 兑底。非本页会话仅当本地 live
       * 时才让位（已在别处释放中/已 cold 的跳过）。
       */
      const yieldModuleSessions = (): Promise<void>[] =>
        Object.values(useSessionStore.getState().sessions)
          .filter(
            (s) =>
              s.session_type === sessionType &&
              !s.read_only &&
              !s.optimistic &&
              s.status !== 'closed' &&
              // 未授权时跳过他页正在生成的会话（非本页 currentId 且 busy），
              // 绝不静默打断；经「确认中止会话」授权后一并纳入释放。
              (authorize || !(s.busy && s.session_id !== originCurrentId)),
          )
          // 授权后对本模块占用会话一律 force（中断其生成中轮次）；未授权仅本页
          // 自己的会话 force（切走即终止）。
          .map((s) => releaseSessionIfIdle(s.session_id, authorize || s.session_id === originCurrentId));
      const targetModel = useUiStore.getState().getDefaultModelFor(sessionType) ?? undefined;
      const createWithConcurrencyRetry = async (): Promise<SessionSummary> => {
        try {
          return await sessionProvider.create({
            sessionType,
            generationMode: mode,
            permissionPolicy: executionPolicy,
            model: targetModel,
            force: authorize,
          });
        } catch (err) {
          // 并发槽位未归还（429）
          if (errorStatus(err) !== 429) throw err;
          // 全局并发槽位被本登录名下「正在生成」的会话占用（可能来自其他模块 /
          // 其他前端应用，本地列表看不到）：未授权时不静默打断，弹「确认中止会话」
          // 征询用户，确认后带 force 重试新建（后端 yield_for_login(force) 中断占用者）。
          if (
            !authorize &&
            (await extractErrorCode(err)) === 'concurrency_generating_conflict'
          ) {
            conflict = true;
            pendingCreateRetryRef.current = {
              modeOverride: opts?.modeOverride,
              replacedSessionId: opts?.replacedSessionId,
            };
            setPendingCreateConfirm(true);
            throw err;
          }
          // 其余 429（交接瞬间：上一个空闲会话仍在收尾）：等一拍、再让位一次重试一遍。
          useUiStore.getState().showToast({
            id: 'create-concurrency-wait',
            level: 'info',
            message: CONCURRENCY_BUSY_MESSAGE,
            spinner: true,
            sticky: true,
            closable: false,
          });
          try {
            await new Promise((resolve) => window.setTimeout(resolve, CREATE_RETRY_DELAY_MS));
            await Promise.all(yieldModuleSessions());
            return await sessionProvider.create({
              sessionType,
              generationMode: mode,
              permissionPolicy: executionPolicy,
              model: targetModel,
              force: authorize,
            });
          } finally {
            useUiStore.getState().dismissToast('create-concurrency-wait');
          }
        }
      };
      await Promise.all(yieldModuleSessions());
      const summary = await createWithConcurrencyRetry();
      // 立即入 store：详情页渲染不依赖列表刷新，创建成功即跳转（不闪 StartView）
      const store = useSessionStore.getState();
      store.addSession(
        summaryToSession(summary, {
          sessionType,
          permissionPolicy: executionPolicy,
          generationMode: mode,
        }),
      );
      store.removeSession(optimisticId);
      // 创建期间用户已切走（点了其他会话）：不强行跳回新会话 —— 会话已在
      // 列表中可随时点入，强行 navigate 会打断用户的当前操作。
      const switchedAway = useSessionStore.getState().currentId !== originCurrentId;
      if (switchedAway) {
        setCreatingAll(false);
        requestSessionListRefresh(sessionType);
        return true;
      }
      // 先跳转再选中，两者同步相邻（URL 是选中会话的唯一真相）：若两者之间
      // 插入 await，URL effect 会在 sidFromUrl 仍为 null 时把 currentId 清回
      // null —— 新会话随即被「切走即释放」误 deactivate，进行中的列表刷新
      // 也会把它从列表移除（replace 只保留第一页 + currentId），表现为
      // 「列表没有新会话、黄点落在断开的会话上」。
      // 基于 agent.route（不含 basename）拼接，Router 自动补 /design_agent 前缀
      navigate(`${agent.route}/${summary.session_id}`);
      store.selectSession(summary.session_id);
      // 切换模式重建：新会话已跳转落地，再清掉旧空壳（0 轮，无内容可丢）。
      // 刷新必须排在删除之后 —— 反序会把删除前的快照（含旧会话）写回列表。
      const staleId = opts?.replacedSessionId;
      const provider = sessionProvider;
      if (staleId && provider) {
        useSessionStore.getState().removeSession(staleId);
        void provider
          .close(staleId)
          .catch(() => {
            /* 软删失败：残留空壳不影响新会话，下次列表刷新可见 */
          })
          .finally(() => requestSessionListRefresh(sessionType));
      } else {
        requestSessionListRefresh(sessionType);
      }
      // StartView 阶段暂存的需求文档：创建后补传入库（移到跳转之后 ——
      // 不阻塞进入会话，也消除 selectSession/navigate 之间的竞态窗口；
      // 首条消息提交时 files 列表仍会包含这些文档，见 useConversation.submit）
      if (pendingFiles.length > 0) {
        const newSid = summary.session_id;
        const files = pendingFiles;
        setPendingFiles([]);
        // 这批里有没有「要改的页面」决定尾注措辞：有页面才提改造基线，
        // 纯资料（生成专区）仍沿用「Agent 将在对话中解析」。
        const uploadEffectNote = files.some((f) => f.role === 'source')
          ? '页面将作为改造基线，资料会先解析'
          : 'Agent 将在对话中解析';
        // 上传 Promise 登记在 pendingUploadsRef：首条消息的提交会等它落地
        // （见 pendingFirst effect），避免与轮次抢跑被 409。
        // 每个文件只入库、不在此逐条提示：成功/失败先收集，Promise.all 后
        // 统一合并成一条，避免多文件时刷屏（与 DocChips 的上传提示一致）。
        const ok: string[] = [];
        const failed: string[] = [];
        const evicted: string[] = [];
        let unsynced = 0;
        // 后端返回的「会话内留存总数」，最终取最后一次成功上传的值
        let total = 0;
        const uploads = Promise.all(
          files.map(async ({ file, role }) => {
            try {
              // 按暂存时点下的按钮角色入库，不再按扩展名推断
              const doc = await uploadSessionFile(newSid, file, role);
              useConversationStore.getState().addUploadedDoc(newSid, doc);
              if (doc.evicted?.length) evicted.push(...doc.evicted);
              if (doc.synced === false) unsynced += 1;
              ok.push(doc.filename);
              total = doc.total ?? total;
            } catch (err) {
              // 展示后端 detail（如「当前正在处理对话轮次」/「会话未活跃」），
              // 不再吞成无信息量的「上传失败」
              const detail =
                (await extractErrorDetail(err)) ?? `文件「${file.name}」上传失败`;
              failed.push(detail);
            }
          }),
        ).then(() => {
          const store = useConversationStore.getState();
          // 服务端按「最多保留 5 个」淘汰了更早的文件：同步移除对应附件卡
          const evictedNames = [...new Set(evicted)];
          for (const name of evictedNames) {
            store.removeUploadedDoc(newSid, `requirement-docs/${name}`);
          }
          const evictedNote =
            evictedNames.length > 0 ? `；已自动删除最早的文件：${evictedNames.join('、')}` : '';
          // 统一「当前保留 N 个」快照口径，避免与上次留存数对不上产生歧义
          if (ok.length === 1 && failed.length === 0) {
            store.addSystemMessage(
              newSid,
              'info',
              `文件「${ok[0]}」上传成功，当前会话共保留 ${total} 个文件（上限 5 个${evictedNote}），${uploadEffectNote}`,
            );
          } else {
            if (ok.length > 0) {
              store.addSystemMessage(
                newSid,
                'info',
                `已上传 ${ok.length} 个文件，当前会话共保留 ${total} 个文件（上限 5 个${evictedNote}），${uploadEffectNote}`,
              );
            }
            if (failed.length > 0) {
              store.addSystemMessage(newSid, 'error', `上传失败：${failed.join('；')}`);
            }
          }
          // 容器未同步：文件已落 backend，提交轮次前会再次收敛
          if (unsynced > 0) {
            store.addSystemMessage(newSid, 'info', '文件已保存，将在下一轮对话同步到会话环境');
          }
        });
        pendingUploadsRef.current.set(newSid, uploads);
        void uploads.finally(() => pendingUploadsRef.current.delete(newSid)).catch(() => {});
      }
      return true;
    } catch (err) {
      // 创建失败：移除乐观占位（用户可重试，不再残留幽灵条目）
      useSessionStore.getState().removeSession(optimisticId);
      setCreatingAll(false);
      // 已弹「确认中止会话」征询用户（全局槽位被生成中会话占用）：不再叠加错误
      // 横幅 —— 用户确认后会自动带 force 重试新建。
      if (!conflict) {
        const mapped = await mapCreateError(err);
        useUiStore.getState().showBanner('error', mapped.text);
      }
      return false;
    }
  };

  /** 输入首条消息：先创建会话（带所选模型 + 策略），成功后自动提交该消息。 */
  const handleFirstMessage = (text: string) => {
    void createSession().then((ok) => {
      if (ok) {
        // 现取 currentId：then 回调中的闭包值可能仍是创建前的旧值
        const sid = useSessionStore.getState().currentId;
        if (sid) setPendingFirst({ sid, text });
      }
    });
  };

  const [previewOpen, setPreviewOpen] = useState(false);
  // 点击顶栏「产物已完成」通知后的自动展开：请求带会话 id，只在匹配本页时消费。
  // 一次性消费（consume）而不是常驻布尔：用户随即手动关掉预览，不会被再次打开。
  const artifactOpenRequest = useUiStore((s) => s.artifactOpenRequest);
  const [activeTurn, setActiveTurn] = useState<number | null>(null);
  // 用户主动钉选某历史轮（在「当前 artifact 集合」下保持；新产物轮到达后由下方 effect 解除）
  const pinnedRef = useRef(false);
  // 上次已知 latestArtifact，用于检测「新产物轮到达」并解除钉选、自动跟随最新
  const lastLatestRef = useRef<number | null>(null);

  // ── 会话栏手动折叠：纯界面局部状态（仅影响当前会话界面）──
  // 不持久化：切会话 / 刷新 / 换用户均恢复展开；预览展开时强制收起
  // （collapsed = preview || manual），关闭预览后恢复用户选择。
  const [historyCollapsed, setHistoryCollapsed] = useState(false);
  const handleToggleCollapsed = useCallback(() => {
    setHistoryCollapsed((v) => !v);
  }, []);

  // 切会话：关闭预览面板、清空预览轮次与钉选态、复位首条消息创建态，
  // 并恢复会话栏默认展开（折叠属当前会话界面的临时状态，不跨会话残留）
  useEffect(() => {
    setPreviewOpen(false);
    setActiveTurn(null);
    // 创建成功后会跳到新会话（currentId 变化）：新建态在此收尾，闸门随之开
    setCreatingAll(false);
    setHistoryCollapsed(false);
    pinnedRef.current = false;
    lastLatestRef.current = null;
  }, [currentId, setCreatingAll]);

  // 列表 summary 不含 permission_policy，选中后懒加载 detail 补齐
  const sid = session?.session_id ?? null;

  // ── 0 轮会话的生成模式切换 ────────────────────────────────────────────
  // 模式是会话级启动参数（建会话时拼进模型 argv），会话内不可改。
  // 因此只有「已建会话但还没产生任何轮次」时才提供切换入口，切换 = 用新模式
  // 重建一个空会话、再清掉旧空壳；有轮次后不再提供，避免同一会话前后混用
  // 两套规范导致产物不可比。
  const modeSwitchVisible =
    !!sid &&
    !!session &&
    sessionType === 'design-taste-frontend' &&
    session.turn_count === 0 &&
    !isReadonlySession(session);
  // 已上传文档会随旧会话一起消失（文件落在会话工作区），此时禁止切换，
  // 不给「点了没反应」或「文件悄悄丢了」两种糟糕体验。
  const modeSwitchUploadedCount = useConversationStore((s) =>
    sid ? (s.conversations[sid]?.uploadedDocs.length ?? 0) : 0,
  );
  const modeSwitchDisabled = creating || modeSwitchUploadedCount > 0;
  const modeSwitchHint =
    modeSwitchUploadedCount > 0
      ? `当前会话已上传 ${modeSwitchUploadedCount} 个文件，切换模式会重建会话并丢失上传记录，请先删除文件`
      : creating
        ? '正在创建会话…'
        : undefined;

  const switchGenerationMode = (mode: GenerationMode) => {
    if (!session || modeSwitchDisabled || mode === session.generation_mode) return;
    // 同步为「新建会话默认模式」：否则切换后下次新建又回到旧选择
    useUiStore.getState().setGenerationMode(mode);
    void createSession({ modeOverride: mode, replacedSessionId: session.session_id });
  };

  // 点击顶栏「产物已完成」通知后的自动展开：请求带会话 id，只在本页匹配时消费。
  // 一次性消费，避免用户手动关掉预览后又被下一次渲染重新打开。
  useEffect(() => {
    if (!artifactOpenRequest || !sid || artifactOpenRequest !== sid) return;
    setPreviewOpen(true);
    useUiStore.getState().consumeArtifactOpen();
  }, [artifactOpenRequest, sid]);

  // 模型切换入口的就绪门控（与输入框 canSubmit 同一信号源）：
  // 「切换会话 / 恢复会话」的建连与 rehydrate 窗口内一律不可切 —— 此刻
  // WebSocket 可能已 OPEN（WebSocketClient.send 只认 readyState，帧会真的发出），
  // 而后端正在 spawn：提交 /model 会 _teardown 掉启动中的进程，并与恢复流程
  // 并发重建同一会话（双进程 / 注册表被覆盖 / WS 挂到孤儿 live）。
  const sessionWsStatus = useWsStore((s) => (sid ? s.status[sid] : undefined));
  const sessionReady = sessionWsStatus === 'ready' || sessionWsStatus === 'evicted';

  // 收敛被中止/释放会话的本地残留执行态：
  // cold 表示容器已归还，不可能真有轮次执行中；但切走时中断的轮次没有终态帧，
  // 且重连补发的增量会让 appendAssistantText 把 turnActive 重新置 true ——
  // 结果是切回后输入栏永久停在「轮次执行中」。故在会话为非 live 时
  // 用 abortActiveTurn 收尾（含「轮次已中断」提示，末尾去重幂等）。
  useEffect(() => {
    if (!sid) return;
    const st = useSessionStore.getState().sessions[sid];
    if (!st || st.status === 'live') return;
    const conv = useConversationStore.getState().conversations[sid];
    if (conv?.turnActive) useConversationStore.getState().abortActiveTurn(sid);
  }, [sid, history.hydrated]);
  const needDetail = session !== undefined && session.permission_policy === undefined;
  useEffect(() => {
    if (!sid || !needDetail) return;
    let cancelled = false;
    void getSession(sid)
      .then((detail) => {
        if (!cancelled) useSessionStore.getState().updateSession(detail);
      })
      .catch(() => {
        // 详情拉取失败不阻塞会话交互
      });
    return () => {
      cancelled = true;
    };
  }, [sid, needDetail]);

  // 下拉显示值跟随「当前会话实际模型」：切换会话、详情到达、运行时切换成功
  // 都由 sessionStore.model 回写显示值 —— 这是「切换会话后下拉显示什么」的
  // 唯一真相，避免沿用上一个会话的模型造成漂移。
  // session.model === undefined（列表项未携带且详情未到）时跳过，
  // 避免把「未知」误显示成「默认模型」。
  const sessionModel = session?.model;
  useEffect(() => {
    const ui = useUiStore.getState();
    if (!sid) {
      // 回到 StartView（无会话）：显示值回到当前界面的默认模型（生成/编辑各自独立）
      ui.setSelectedModel(ui.getDefaultModelFor(sessionType));
      return;
    }
    if (sessionModel === undefined) return;
    ui.setSelectedModel(sessionModel ?? null);
  }, [sid, sessionModel, sessionType, modelOptions]);

  // 产物轮次（多轮切换条数据源）
  const artifactTurns = useMemo(
    () => extractArtifactTurns(conversation.messages),
    [conversation.messages],
  );
  // 轮次 → 产物真实文件名（历史回显 / WS complete 帧下发；仅预览标题展示用）
  const artifactFilenames = useMemo(() => {
    const map: Record<number, string | undefined> = {};
    for (const m of conversation.messages) {
      if (m.kind === 'assistant' && m.filename) map[m.turnIndex] = m.filename;
    }
    return map;
  }, [conversation.messages]);
  const latestArtifact = artifactTurns.length > 0 ? artifactTurns[artifactTurns.length - 1] : null;

  // 多轮产物预览轮次（activeTurn 单一权威）：仅由 artifactTurns/latestArtifact 推导，
  // 不依赖 turnActive 与 artifact 的到达时序（派生优先级：钉选 > 最新）。
  // 预览面板不再自动展开（含恢复会话/历史回显/新产物到达）：用户点击对话内
  // 产物卡片（openArtifact）或头部按钮才展开 —— 恢复会话时用户往往想先
  // 改细节，自动弹出详情面板会打断输入。
  useEffect(() => {
    const prevLatest = lastLatestRef.current;
    // 用户钉选后若又产出新产物轮，则解除钉选、自动跟随最新
    if (prevLatest !== null && latestArtifact !== prevLatest) {
      pinnedRef.current = false;
    }
    lastLatestRef.current = latestArtifact;

    const next = resolveActiveTurn(activeTurn, artifactTurns, pinnedRef.current);
    if (next !== activeTurn) {
      setActiveTurn(next);
    }
  }, [artifactTurns, latestArtifact, activeTurn]);

  /** 点击对话内产物卡片：钉选该轮并展开右栏详情预览。 */
  const openArtifact = useCallback((turnIndex: number) => {
    pinnedRef.current = true;
    setActiveTurn(turnIndex);
    setPreviewOpen(true);
  }, []);

  /** 收藏成功 → 同步会话 store（收藏按钮随即点亮；再次收藏为幂等无副作用）。 */
  const handleTurnSaved = useCallback(
    (turnIndex: number, saved: boolean) => {
      if (!currentId) return;
      useConversationStore.getState().setTurnSaved(currentId, turnIndex, saved);
    },
    [currentId],
  );

  const readonly = session ? isReadonlySession(session) : false;
  // 交接闸门状态：有（其他）会话正在释放 → 本会话 WS 尚未建连，显式提示而非静默等待
  const handingOff = useSessionHandoffStore((s) => Object.keys(s.pending).length > 0);
  const wsStatus = conversation.ws.status;
  const waking =
    session !== undefined &&
    canResumeSession(session) &&
    session.status === 'cold' &&
    (wsStatus === 'connecting' || wsStatus === 'reconnecting');

  // 并发准入自愈（QUOTA_EXCEEDED）：本会话被后端以「并发配额超限」拒绝时，
  // 若本地仍有其它 live 会话占位（切换竞态 / 其它入口残留 / 多窗口），先
  // 释放它们再自动重连 —— 用户实际只有一并发，不该被迫手动重试或刷新页面。
  // 每个会话只自愈一次，避免「释放 ↔ 重试」死循环。
  const quotaHealedRef = useRef<Set<string>>(new Set());
  useEffect(() => {
    if (!currentId || wsStatus !== 'quota_exceeded') return;
    if (quotaHealedRef.current.has(currentId)) return;
    const others = Object.values(useSessionStore.getState().sessions).filter(
      (s) => s.session_id !== currentId && s.status === 'live' && !s.read_only,
    );
    if (others.length === 0) return;
    quotaHealedRef.current.add(currentId);
    void (async () => {
      for (const s of others) {
        await releaseSessionIfIdle(s.session_id);
      }
      // 闸门随之关闭 → useWebSocket 的建连 effect 重入并重新连接本会话
    })();
  }, [currentId, wsStatus, releaseSessionIfIdle]);

  // 模型切换通道②：会话空闲态经 WS 提交 /model 命令（乐观更新，回执见消息流）
  const runtimeSwitch =
    capabilities?.modelSwitch && session && !readonly && history.hydrated
      ? (model: string) => {
          // 就绪门控双保险：未就绪时入口已禁用（disabled），此处再拦一次，
          // 确保「恢复会话 / 切换会话」过程中绝不把 /model 发到正在 spawn 的后端。
          if (!sessionReady) return false;
          // WS 未就绪时必须直接返回 false，**不能**落到 conversation.submit 的
          // REST 兜底：REST 通道把 /model 当普通轮次消费（切换确有副作用，但不产出
          // 轮次终态 → 接口 502），且 WS 侧收不到 model_switched 回执 → 切换中状态
          // 卡到 90s 兜底、下拉显示态与后端实际模型不一致。
          // 返回 false 走 ModelSelector 既有的「会话未就绪」提示。
          const wsState = conversation.ws.status;
          if (wsState !== 'ready' && wsState !== 'evicted') return false;
          return conversation.submit(modelSwitchCommand(model));
        }
      : undefined;

  const inputTools = (
    <>
      {capabilities?.modelSwitch && (
        <ModelSelector
          disabled={conversation.turnActive || readonly || !sessionReady}
          sessionType={sessionType}
          onRuntimeSwitch={runtimeSwitch}
        />
      )}
      {/* 执行策略挨着模型选择；切换仅持久化偏好，随下一次提交静默生效 */}
      <PolicySelector disabled={readonly} />
      {/* 轮次执行中禁用：后端 upload_doc 对 busy 会话返回 409（上传只写盘、
          但提交轮次前会重新对齐文档，故仍按忙时拒绝），禁用优于让用户点了才报错 */}
      {capabilities?.upload && sid && (
        isEditSpace ? (
          // 编辑专区两个按钮：原型存量（要改造的对象）与文件（改正什么样）分开传
          <>
            <UploadButton
              sid={sid}
              role="source"
              label="上传已有页面"
              tipLines={SOURCE_UPLOAD_TIP_LINES}
              disabled={conversation?.turnActive || readonly}
            />
            <UploadButton
              sid={sid}
              role="requirement"
              label="上传需求文件"
              className="btn-upload-blue"
              tipLines={EDIT_DOC_UPLOAD_TIP_LINES}
              disabled={conversation?.turnActive || readonly}
            />
          </>
        ) : (
          <UploadButton
            sid={sid}
            role={uploadRole}
            disabled={conversation?.turnActive || readonly}
          />
        )
      )}
    </>
  );

  const previewLabel = mediaType.startsWith('video/') ? '视频预览' : '产物预览';

  // 仅在「网页原型界面生成助手」模块的对话框下方展示提示横幅
  const showBanner = agent?.id === 'ui-prototype';

  // ── 「人物场景视频」视图（仅文生视频模块）──
  // 顶栏以下的全部内容（会话区 / 历史会话区 / 对话区 / 产物预览）整体替换为
  // 内嵌 .env 配置链接的视图（见 modules/person-scene）。此处只替换渲染内容：
  // 组件保持挂载（keep-alive）—— WS 连接、会话与进行中轮次全部保留，切回即恢复；
  // 离开模块仍由上方卸载逻辑按既有语义释放会话。
  if (agent?.id === 'video-generation' && videoViewMode === 'person-scene') {
    return <PersonSceneVideoView />;
  }

  return (
    <section
      className={`page-detail visible view-fade-in${previewOpen ? ' preview-open' : ''}${
        historyCollapsed ? ' history-collapsed' : ''
      }`}
      // 不可见的 WS 状态测试钩子（e2e 依赖，视觉零影响）
      data-ws-status={wsStatus}
    >
      {/* 产物预览展开时自动收起会话列表：三域统一，对话区随之左移占满；
          手动折叠（historyCollapsed）由头部按钮 / 折叠展开条切换，状态持久化 */}
      <SessionHistory
        onNewSession={(authorize) => void createSession({ authorizeInterrupt: authorize })}
        creating={creating}
        collapsed={previewOpen || historyCollapsed}
        showRail={historyCollapsed}
        onToggleCollapsed={handleToggleCollapsed}
      />

      <div className="panel-chat">
        {session && currentId ? (
          <>
            {/* 标题绝对居中于对话区宽度、操作按钮（产物预览等）靠右缘：
                标题 position:absolute + left:50% + translateX(-50%)，不参与
                flex 布局，左右两侧由按钮容器独占；chat-header 需 position:
                relative（demo.css 已提供）。为让标题相对「对话区全宽」居中，
                需撤掉 header 的 860 内边距限宽 —— 在 demo.css 中处理。 */}
            <div className="chat-header" style={{ position: 'relative' }}>
              <div className="chat-header-title" style={{ position: 'absolute', left: '50%', transform: 'translateX(-50%)', display: 'flex', alignItems: 'center', gap: 10, whiteSpace: 'nowrap' }}>
                <span title={sessionFullTitle(session.title, agent)}>
                  {sessionDisplayTitle(session.title, agent)}
                </span>
                {session.session_type === 'design-taste-frontend' && (
                  <span className="generation-mode-badge">
                    {GENERATION_MODE_LABELS[session.generation_mode ?? 'default']}
                  </span>
                )}
              </div>
              <div className="chat-header-right" style={{ marginLeft: 'auto' }}>
                <button
                  type="button"
                  className={`btn-preview-toggle${previewOpen ? ' active' : ''}`}
                  aria-pressed={previewOpen}
                  onClick={() => setPreviewOpen((v) => !v)}
                >
                  <MonitorIcon />
                  {previewLabel}
                </button>
              </div>
            </div>

            {handingOff ? (
              <HandoffNotice />
            ) : waking ? (
              <WakeupNotice status={session.status} />
            ) : (
              <LifecycleNotice
                session={session}
                wsStatus={wsStatus}
                onRetry={conversation.ws.retry}
              />
            )}

            <ChatView
              session={session}
              conversation={conversation}
              hydrating={history.loading}
              hydrateError={history.error}
              onRetryHydrate={history.retry}
              inputTools={inputTools}
              inputTopSlot={
                modeSwitchVisible || (capabilities?.upload && !!sid) ? (
                  <>
                    {modeSwitchVisible && (
                      <GenerationModeSelector
                        value={session?.generation_mode ?? 'default'}
                        onChange={switchGenerationMode}
                        disabled={modeSwitchDisabled}
                        disabledHint={modeSwitchHint}
                      />
                    )}
                    {capabilities?.upload && sid ? <UploadedDocsBar sid={sid} /> : null}
                  </>
                ) : null
              }
              onOpenArtifact={openArtifact}
            />
          </>
        ) : (
          agent && (
            <StartView
              agent={agent}
              onFirstMessage={handleFirstMessage}
              disabled={creating}
              // 上传文档（无会话时暂存 File，建会话后统一上传），与历史会话工具行一致
              showUpload={capabilities?.upload ?? false}
              pendingFiles={pendingFiles}
              onPickFile={addPendingFile}
              onRemovePendingFile={removePendingFile}
              banner={
                showBanner ? (
                  <div className="workspace-banner">
                    <span className="workspace-banner-label">交融通答疑群: </span>
                    <span>2431197608</span>
                  </div>
                ) : null
              }
            />
          )
        )}
      </div>

      <ArtifactPreview
        open={previewOpen}
        onClose={() => setPreviewOpen(false)}
        sid={sid}
        artifactTurns={artifactTurns}
        turnFilenames={artifactFilenames}
        activeTurn={activeTurn}
        onSelectTurn={(turn) => {
          // 用户显式选择历史轮次 → 钉选（不被后续自动推进覆盖，直到新产物轮到达）
          pinnedRef.current = true;
          setActiveTurn(turn);
        }}
        mediaType={mediaType}
        generationMode={session?.generation_mode}
        showTurnSwitcher={agent?.capabilities.multiRoundPreview ?? true}
        savedTurns={savedTurns}
        onSaveStateChange={handleTurnSaved}
      />

      {/* 新建撞「全局并发槽位被生成中会话占用」（可能他模块 / 他前端，本地列表
          看不到）：弹「确认中止会话」征询用户，确认后带 force 重试新建（后端
          yield_for_login(force) 中断占用者）。与切换 / 返回首页同一确认交互。 */}
      <SessionLeaveConfirm
        open={pendingCreateConfirm}
        onCancel={() => setPendingCreateConfirm(false)}
        onConfirm={() => {
          setPendingCreateConfirm(false);
          // 带本次被拦下的建会话意图重试（模式覆盖 / 待替换旧空壳）
          void createSession({ ...pendingCreateRetryRef.current, authorizeInterrupt: true });
        }}
      />
    </section>
  );
}

const MAX_HEADER_TITLE_CHARS = 15;

/** 工作台完整标题（悬停 tooltip 用）：会话标题优先，回退模块名（不暴露会话 id）。 */
function sessionFullTitle(title: string | null | undefined, agent?: AgentDescriptor): string {
  return (title ?? '').replace(/\s+/g, ' ').trim() || agent?.title || '设计工作台';
}

/** 工作台展示标题：超过 15 个字符截断并补「…」，避免长输入撑爆顶栏。 */
function sessionDisplayTitle(title: string | null | undefined, agent?: AgentDescriptor): string {
  const full = sessionFullTitle(title, agent);
  const chars = Array.from(full);
  return chars.length > MAX_HEADER_TITLE_CHARS
    ? `${chars.slice(0, MAX_HEADER_TITLE_CHARS).join('')}…`
    : full;
}

/** 把创建接口返回的 summary 转为 store 用的 Session（补齐会话级字段，供详情页立即渲染）。 */
function summaryToSession(
  summary: SessionSummary,
  opts: {
    sessionType: SessionType;
    permissionPolicy: PermissionPolicy;
    generationMode: GenerationMode;
  },
): Session {
  return {
    session_id: summary.session_id,
    status: summary.status as SessionStatus,
    session_type: opts.sessionType,
    generation_mode: summary.generation_mode ?? opts.generationMode,
    turn_count: summary.turn_count,
    created_at: summary.created_at,
    last_active_at: summary.last_active_at,
    title: summary.title,
    resumable: summary.resumable,
    read_only: summary.read_only,
    permission_policy: opts.permissionPolicy,
    // 后端 create/get 返回会话当前模型（extra_args 的 --model），
    // 供详情页下拉立即回显，无需再等一次详情请求。
    model: summary.model ?? null,
    busy: summary.busy ?? false,
  };
}
