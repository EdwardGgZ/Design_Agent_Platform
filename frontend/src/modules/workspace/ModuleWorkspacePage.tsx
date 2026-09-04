// 通用模块工作台（三技能共用，重写自 video 模块页）：
// 编排逻辑保持三步严格串行（hydrateHistory → setLastTurnIndex → WS 建连），
// 呈现层完全由 AgentRegistry 描述符派生：
// - 左侧 SessionHistory（新建按钮 + 标题，不暴露 id/status）
// - 中栏 chat-header（模块名）+ ChatView（terminal 模式不在前端开放）
// - 右栏 ArtifactPreview（按 artifactMediaTypes 渲染 video/html/svg）
// 无会话时展示 StartView（hero + 示例提示词 + 首条消息即建会话）。

import { FileText, Loader2, Snowflake, X } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ChangeEvent } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { extractErrorDetail, mapCreateError } from '../../api/client';
import { deleteSessionFile, getSession, uploadSessionFile } from '../../api/sessions';
import { recordModuleAccess } from '../../api/stats';
import { ChatView } from '../../components/Chat/ChatView';
import { PolicySelector } from '../../components/Chat/PolicySelector';
import { useConversation } from '../../hooks/useConversation';
import { requestSessionListRefresh, useSessionList } from '../../hooks/useSessionList';
import { useTurnHistory } from '../../hooks/useTurnHistory';
import { getAgentByRoute, stripBasePath } from '../../platform/registry';
import type { AgentDescriptor, SessionSummary } from '../../platform/types';
import { useConversationStore } from '../../store/conversationStore';
import type { UploadDocResponse } from '../../types/api';
import { useSessionStore } from '../../store/sessionStore';
import { useUiStore } from '../../store/uiStore';
import type { PermissionPolicy, Session, SessionStatus, SessionType } from '../../types/session';
import { canResumeSession, isReadonlySession } from '../../types/session';
import { MonitorIcon } from '../../shared/icons';
import { WAKEUP_SLOW_HINT_MS } from '../../utils/constants';
import { modelSwitchCommand } from '../../utils/model';
import { ArtifactPreview } from './ArtifactPreview';
import { ModelSelector } from './ModelSelector';
import { SessionHistory } from './SessionHistory';
import { StartView } from './StartView';
import { extractArtifactTurns, resolveActiveTurn } from './artifactTurns';

/** 终态提示文案：closed 仅可回看历史。 */
const TERMINAL_NOTICE: Partial<Record<SessionStatus, string>> = {
  closed: '会话已关闭，不可再对话；历史消息与文件仍可回看',
};

/** 功能性生命周期提示（不展示内部状态值，只说明当前可交互性）。
 * creating 态不再单独提示 —— 等待容器时间归入「模型思考」气泡（ChatView 呈现）。 */
function LifecycleNotice({ session }: { session: Session }) {
  if (session.status === 'cold') {
    return (
      /* 提示内容在对话区宽度内水平居中（相对上方居中标题同一条中心线） */
      <div
        className="text-warn flex items-center justify-center gap-2 px-4 py-2 text-xs"
        role="status"
      >
        <Snowflake size={13} />
        会话已冷却，提交新消息将自动唤醒（首轮响应较慢）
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
      ? '正在尝试恢复会话（从快照重建容器，可能需要数十秒）…'
      : '正在唤醒会话（拉起容器并恢复数据，可能需要数十秒）…';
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

/** 上传需求文档（pdf/docx/pptx/html/md/txt）：后端保存源文件，Agent 在对话中
 * 调用 read-document 技能解析为 markdown；上传成功后文件进入会话状态
 * （uploadedDocs），随每次消息提交注入 Agent 作为需求说明。 */
const UPLOAD_ACCEPT = '.pdf,.docx,.pptx,.html,.md,.txt';
/** 稳定空引用（避免 selector 每次返回新数组导致重渲染循环）。 */
const EMPTY_DOCS: UploadDocResponse[] = [];
/** 稳定空引用（savedTurns selector 默认值，避免每帧新数组）。 */
const EMPTY_SAVED_TURNS: number[] = [];

function UploadButton({ sid }: { sid: string }) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);

  const handlePick = useCallback(
    async (e: ChangeEvent<HTMLInputElement>) => {
      const file = e.target.files?.[0];
      e.target.value = ''; // 清空以允许重复选择同一文件
      if (!file || !sid) return;
      setUploading(true);
      try {
        const doc = await uploadSessionFile(sid, file);
        useConversationStore.getState().addUploadedDoc(sid, doc);
        useConversationStore
          .getState()
          .addSystemMessage(sid, 'info', `需求文档「${doc.filename}」上传成功，Agent 将在对话中解析`);
      } catch (err) {
        const detail = (await extractErrorDetail(err)) ?? '上传失败';
        useConversationStore.getState().addSystemMessage(sid, 'error', detail);
      } finally {
        setUploading(false);
      }
    },
    [sid],
  );

  return (
    <div className="upload-wrap">
      <input
        ref={inputRef}
        type="file"
        accept={UPLOAD_ACCEPT}
        className="upload-input-hidden"
        onChange={(e) => void handlePick(e)}
        disabled={uploading}
      />
      <button
        type="button"
        className="btn-toolbar btn-upload"
        onClick={() => inputRef.current?.click()}
        disabled={uploading}
        title="上传需求说明文档（pdf/docx/pptx/html），Agent 将在对话中调用 read-document 技能解析"
      >
        {uploading ? <Loader2 size={14} className="animate-spin" /> : <FileText size={14} />}
        {uploading ? '上传中…' : '上传文档'}
      </button>
    </div>
  );
}

/** 字节数 → 展示文案（附件卡副标题用，格式对齐原型 formatSize）。 */
function formatDocSize(n: number): string {
  if (n >= 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} B`;
}

/** 扩展名 → 图标底色类型（照搬「聊天输入框文件上传优化.html」getIconType）。 */
function docIconType(name: string): string {
  const ext = name.split('.').pop()?.toLowerCase() ?? '';
  if (['md', 'markdown'].includes(ext)) return 'md';
  if (ext === 'pdf') return 'pdf';
  if (['doc', 'docx', 'txt'].includes(ext)) return 'doc';
  if (['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg'].includes(ext)) return 'img';
  if (['js', 'ts', 'py', 'java', 'c', 'cpp', 'go', 'rs', 'html', 'css', 'json', 'xml', 'yml', 'yaml', 'sh'].includes(ext)) return 'code';
  return 'generic';
}

/** 图标底色类型 → 30×30 圆角块的底色/前景色（原型 .file-ico.* 精确色值）。 */
const DOC_ICON_CLASS: Record<string, string> = {
  md: 'bg-[#fef3c7] text-[#d97706]',
  pdf: 'bg-[#fee2e2] text-[#dc2626]',
  doc: 'bg-[#dbeafe] text-[#2563eb]',
  img: 'bg-[#dcfce7] text-[#16a34a]',
  code: 'bg-[#f3e8ff] text-[#7c3aed]',
  generic: 'bg-[#eef2ff] text-[#3d6ef7]',
};

/** 已上传需求文档附件卡（显示在输入框顶部、输入文本上方）。
 *  样式逐像素对齐「聊天输入框文件上传优化.html」的 .file-chip：
 *  44px 高卡片 / 30×30 分色文件图标 / 13px 加粗文件名 + ext 徽章与大小 /
 *  22×22 关闭按钮（hover 红底红字）/ chipIn 入场动画。 */
function UploadedDocsBar({ sid }: { sid: string }) {
  const uploadedDocs = useConversationStore((s) =>
    sid ? (s.conversations[sid]?.uploadedDocs ?? EMPTY_DOCS) : EMPTY_DOCS,
  );
  const handleDelete = useCallback(
    async (doc: UploadDocResponse) => {
      try {
        await deleteSessionFile(sid, doc.filename);
      } catch {
        // 后端删除失败（文件已不存在等）也清理本地 chip，避免残留
      }
      useConversationStore.getState().removeUploadedDoc(sid, doc.path);
    },
    [sid],
  );
  if (uploadedDocs.length === 0) return null;
  return (
    <div
      // 附件区相对输入框卡片的空隙用 margin（不贴卡片上/左/右边缘）：
      //   上 12px、下 4px、左右 16px（与输入文字左缘对齐；
      //   输入文字自身带 14px 顶部 padding，总空隙约 18px）
      className="flex flex-wrap gap-2"
      role="list"
      aria-label="已上传需求文档"
      style={{ margin: '12px 16px 4px' }}
    >
      {/* chipIn 入场动画（原型 @keyframes chipIn）：组件内 <style>，不污染全局 */}
      <style>{`@keyframes oh-chip-in{from{opacity:0;transform:translateY(-6px) scale(.96)}to{opacity:1;transform:translateY(0) scale(1)}}`}</style>
      {uploadedDocs.map((doc) => {
        const ext = (doc.filename.split('.').pop() ?? '').toUpperCase();
        const iconType = docIconType(doc.filename);
        return (
          <div
            key={doc.path}
            role="listitem"
            title={doc.path}
            className="flex h-11 min-w-0 max-w-[260px] flex-none items-center gap-2.5 rounded-[10px] border border-[#e7e8ec] bg-[#f7f8fa] transition-all duration-150 hover:border-[#d6d8dd] hover:bg-[#f0f2f5]"
            style={{ animation: 'oh-chip-in .25s ease-out', paddingLeft: '11px', paddingRight: '14px' }}
          >
            {/* 30×30 分色文件图标（原型 .file-ico） */}
            <div className={`flex h-[30px] w-[30px] flex-none items-center justify-center rounded-lg ${DOC_ICON_CLASS[iconType] ?? DOC_ICON_CLASS.generic}`}>
              <FileText size={16} />
            </div>
            <div className="min-w-0 flex-1">
              <div className="truncate text-[13px] font-semibold leading-[1.3] text-[#1c1f26]">
                {doc.filename}
              </div>
              <div className="mt-px flex items-center gap-1.5 text-[11px] text-[#9aa0ad]">
                <span className="rounded bg-[#f0f2f5] px-[5px] text-[10px] font-semibold text-[#5f6472]">
                  {ext || 'FILE'}
                </span>
                <span>{formatDocSize(doc.size)}</span>
              </div>
            </div>
            <button
              type="button"
              className="flex h-[22px] w-[22px] flex-none items-center justify-center rounded-md text-[#9aa0ad] transition-all duration-150 hover:bg-[#fdecec] hover:text-[#dc2626]"
              onClick={() => void handleDelete(doc)}
              aria-label={`移除 ${doc.filename}`}
              title="移除该文档（不再随消息注入 Agent）"
            >
              <X size={13} strokeWidth={2.5} />
            </button>
          </div>
        );
      })}
    </div>
  );
}

export function ModuleWorkspacePage() {
  const currentId = useSessionStore((s) => s.currentId);
  const selectedModel = useUiStore((s) => s.selectedModel);
  const executionPolicy = useUiStore((s) => s.executionPolicy);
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
  const releasedRef = useRef<Set<string>>(new Set());
  const providerRef = useRef(sessionProvider);
  useEffect(() => {
    providerRef.current = sessionProvider;
  }, [sessionProvider]);

  const releaseSessionIfIdle = useCallback((sid: string) => {
    const st = useSessionStore.getState();
    const s = st.sessions[sid];
    if (!s || s.status !== 'live' || s.read_only) return;
    if (releasedRef.current.has(sid)) return;
    releasedRef.current.add(sid);
    // 乐观标记 COLD：列表不闪回 live；后端失败时由会话列表刷新纠正
    st.patchSession(sid, { status: 'cold' });
    void providerRef.current?.deactivate(sid).catch(() => {
      // deactivate 失败（404/409 等）说明会话已不在 live，忽略
    });
  }, []);

  // 切走即释放：currentId 从 A → B/null 时，A 若无进行中轮次则立即释放
  useEffect(() => {
    const prev = prevSidRef.current;
    prevSidRef.current = currentId;
    if (prev && prev !== currentId) releaseSessionIfIdle(prev);
  }, [currentId, releaseSessionIfIdle]);

  // 返回主页（组件卸载）时释放当前 live 会话。
  // 延迟 0ms 防误杀：StrictMode 开发态双挂载（mount→unmount→mount）时，
  // 重挂载的 effect body 会清掉卸载期挂起的定时器，避免刚进入页面即释放。
  const unmountTimerRef = useRef<number | null>(null);
  useEffect(() => {
    if (unmountTimerRef.current != null) window.clearTimeout(unmountTimerRef.current);
    unmountTimerRef.current = null;
    return () => {
      if (unmountTimerRef.current != null) window.clearTimeout(unmountTimerRef.current);
      unmountTimerRef.current = window.setTimeout(() => {
        unmountTimerRef.current = null;
        const sid = prevSidRef.current;
        if (sid) releaseSessionIfIdle(sid);
      }, 0);
    };
  }, [releaseSessionIfIdle]);

  // 首条消息即建会话：创建中态 + 待提交文本（创建成功后自动提交第一条消息）
  // 待提交文本绑定创建出的 sid：历史/WS 未就绪时保留，就绪后自动提交；切会话则丢弃
  const [creating, setCreating] = useState(false);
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
    conversation.submit(pendingFirst.text);
  }, [pendingFirst, currentId, conversation]);

  /** 创建会话（带当前所选模型 + 执行策略）并跳转；失败时 F4 映射为横幅就地提示。 */
  const createSession = async (): Promise<boolean> => {
    if (creating || !sessionProvider || !agent) return false;
    setCreating(true);
    try {
      // 新建自动让位（tenant_max_concurrent=1）：旧 live 会话占位会让创建
      // 被 429 拒绝（进入排队）。新建即表达切换意图 —— deactivate 将快照
      // 存 MinIO（COLD，可随时恢复），无数据丢失。配额按用户全局计
      // （不限模块类型）；此处为最优路径，store 状态过期时由后端
      // yield_for_login 兜底（创建端点 429 前让位重试一次）。
      // 注意：只让位「本模块」的 live 会话。其他模块仍在执行/占位的会话
      // 不属于本次“新建即切换”意图，不在此停用（否则会出现跨模块
      // “会话串”——如 UI 设计执行中，进视频模块新建会话把 UI 会话杀掉）；
      // 跨模块占位由后端 yield_for_login（仅让位空闲）+ 429 排队语义兜底。
      const store0 = useSessionStore.getState();
      const occupying = Object.values(store0.sessions).filter(
        (s) => s.status === 'live' && s.session_type === sessionType,
      );
      for (const s of occupying) {
        try {
          await sessionProvider.deactivate(s.session_id);
        } catch {
          // 让位失败：继续创建，由后端准入层裁决
        }
      }
      const summary = await sessionProvider.create({
        sessionType,
        permissionPolicy: executionPolicy,
        model: selectedModel ?? undefined,
      });
      // 立即入 store：详情页渲染不依赖列表刷新，创建成功即跳转（不闪 StartView）
      const store = useSessionStore.getState();
      store.addSession(
        summaryToSession(summary, { sessionType, permissionPolicy: executionPolicy }),
      );
      store.selectSession(summary.session_id);
      requestSessionListRefresh(sessionType);
      // 基于 agent.route（不含 basename）拼接，Router 自动补 /design_agent 前缀
      navigate(`${agent.route}/${summary.session_id}`);
      return true;
    } catch (err) {
      setCreating(false);
      const mapped = await mapCreateError(err);
      useUiStore.getState().showBanner('error', mapped.text);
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
  const [activeTurn, setActiveTurn] = useState<number | null>(null);
  // 用户主动钉选某历史轮（在「当前 artifact 集合」下保持；新产物轮到达后由下方 effect 解除）
  const pinnedRef = useRef(false);
  // 上次已知 latestArtifact，用于检测「新产物轮到达」并解除钉选、自动跟随最新
  const lastLatestRef = useRef<number | null>(null);

  // 切会话：关闭预览面板、清空预览轮次与钉选态，并复位首条消息创建态
  useEffect(() => {
    setPreviewOpen(false);
    setActiveTurn(null);
    setCreating(false);
    pinnedRef.current = false;
    lastLatestRef.current = null;
  }, [currentId]);

  // 列表 summary 不含 permission_policy，选中后懒加载 detail 补齐
  const sid = session?.session_id ?? null;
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
  const wsStatus = conversation.ws.status;
  const waking =
    session !== undefined &&
    canResumeSession(session) &&
    session.status === 'cold' &&
    (wsStatus === 'connecting' || wsStatus === 'reconnecting');

  // 模型切换通道②：会话空闲态经 WS 提交 /model 命令（乐观更新，回执见消息流）
  const runtimeSwitch =
    capabilities?.modelSwitch && session && !readonly && history.hydrated
      ? (model: string) => conversation.submit(modelSwitchCommand(model))
      : undefined;

  const inputTools = (
    <>
      {capabilities?.modelSwitch && (
        <ModelSelector disabled={conversation.turnActive || readonly} onRuntimeSwitch={runtimeSwitch} />
      )}
      {/* 执行策略挨着模型选择；切换仅持久化偏好，随下一次提交静默生效 */}
      <PolicySelector disabled={readonly} />
      {capabilities?.upload && sid && <UploadButton sid={sid} />}
    </>
  );

  const previewLabel = mediaType.startsWith('video/') ? '视频预览' : '产物预览';

  return (
    <section
      className={`page-detail visible view-fade-in${previewOpen ? ' preview-open' : ''}`}
      // 不可见的 WS 状态测试钩子（e2e 依赖，视觉零影响）
      data-ws-status={wsStatus}
    >
      {/* 产物预览展开时收起会话列表：三域统一，对话区随之左移占满 */}
      <SessionHistory
        onNewSession={() => void createSession()}
        creating={creating}
        collapsed={previewOpen}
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
                {sessionDisplayTitle(session.title, agent)}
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

            {waking ? (
              <WakeupNotice status={session.status} />
            ) : (
              <LifecycleNotice session={session} />
            )}

            <ChatView
              session={session}
              conversation={conversation}
              hydrating={history.loading}
              hydrateError={history.error}
              onRetryHydrate={history.retry}
              inputTools={inputTools}
              inputTopSlot={capabilities?.upload && sid ? <UploadedDocsBar sid={sid} /> : null}
              onOpenArtifact={openArtifact}
            />
          </>
        ) : (
          agent && <StartView agent={agent} onFirstMessage={handleFirstMessage} disabled={creating} />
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
        showTurnSwitcher={agent?.capabilities.multiRoundPreview ?? true}
        savedTurns={savedTurns}
        onSaveStateChange={handleTurnSaved}
      />

    </section>
  );
}

/** 工作台标题：会话标题优先，回退模块名（不暴露会话 id）。 */
function sessionDisplayTitle(title: string | null | undefined, agent?: AgentDescriptor): string {
  return (title ?? '').trim() || agent?.title || '设计工作台';
}

/** 把创建接口返回的 summary 转为 store 用的 Session（补齐会话级字段，供详情页立即渲染）。 */
function summaryToSession(
  summary: SessionSummary,
  opts: { sessionType: SessionType; permissionPolicy: PermissionPolicy },
): Session {
  return {
    session_id: summary.session_id,
    status: summary.status as SessionStatus,
    session_type: opts.sessionType,
    turn_count: summary.turn_count,
    created_at: summary.created_at,
    last_active_at: summary.last_active_at,
    title: summary.title,
    resumable: summary.resumable,
    read_only: summary.read_only,
    permission_policy: opts.permissionPolicy,
  };
}
