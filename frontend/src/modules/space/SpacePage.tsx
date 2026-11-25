// 个人空间：tab 派生自 AgentRegistry，
// 数据一律经 ArtifactProvider.aggregate 聚合，按能力域展示产物卡片。

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
} from 'react';
import { HtmlPreview } from '../../components/Artifact/HtmlPreview';
import { ModalShell } from '../../components/Common/ModalShell';
import { artifactSourceUrl } from '../../api/sessions';
import { UNAVAILABLE_NOTICE, isAgentUnavailable, listAgents } from '../../platform/registry';
import { fetchSpaceCounts } from '../../platform/sessionServiceAdapter';
import type { AgentDescriptor, ArtifactRef } from '../../platform/types';
import { useUiStore } from '../../store/uiStore';
import { moduleIconFor } from '../../shared/moduleIcon';
import { formatSessionTime } from '../../utils/format';
import { MediaPlayer } from '../workspace/MediaPlayer';
import { SavedTab } from './SavedTab';
import { HtmlThumb } from './HtmlThumb';
import { VideoThumb } from './VideoThumb';
import './spacePage.css';
import { pageCount, pageSlice } from './paging';
import { thumbTypeLabel } from './spaceLabels';
import { useAgentAssets } from './useVideoAssets';

/** 收藏分区 tab id（不属于任何能力域 agent）。 */
const SAVED_TAB_ID = 'saved';
const SAVED_LIMIT = 50;

/**
 * tab 栏悬浮时滚轮横向滚动：浏览器滚轮默认只作用于纵向，
 * 这里把纵向滚轮增量映射为 scrollLeft，tab 超宽时无需按住 Shift。
 * 仅在容器确有横向溢出时拦截默认行为，未溢出时放行（不阻断页面纵向滚动）。
 * 注意：React 的 onWheel 是 passive 监听，preventDefault 会失效，故用原生监听。
 * 实现走 useRef + useEffect（卸载时解绑）：callback ref 返回清理函数是
 * React 19 专属语法，React 18 会触发「Unexpected return value from a
 * callback ref」告警且不执行清理。
 */
const TAB_WHEEL_OPTIONS = { passive: false } as const;

/** agent.id → 缩略图渐变类（thumb-ui/thumb-drawio/thumb-video）。 */
const THUMB_CLASS: Record<string, string> = {
  'ui-prototype': 'thumb-ui',
  'drawio-diagram': 'thumb-drawio',
  'video-generation': 'thumb-video',
};

/** 个人空间记住用户上次访问的 tab（localStorage 持久化）。 */
const SPACE_TAB_KEY = 'design-agent.space.active-tab';

/**
 * 自适应网格列数：callback ref 在网格元素挂载时（无论数据何时加载完）即测量一次，
 * 再用 ResizeObserver 跟随容器宽度变化重排，结果写 inline style 覆盖 CSS auto-fill。
 * 相比 useLayoutEffect + 固定 ref：网格元素晚于 effect 挂载时（loading 先行），
 * 后者会因 deps 不变而永不重跑、列数永远停在初始 1，导致全部单列。
 */
function useGridColumns<T extends HTMLElement>(
  minCardWidth: number,
  gap: number,
  maxColumns = Infinity,
) {
  const [cols, setCols] = useState(1);
  const roRef = useRef<ResizeObserver | null>(null);

  const gridRef = useCallback(
    (el: T | null) => {
      // 元素卸载或 ref 重绑时，先断开旧的观察器
      roRef.current?.disconnect();
      roRef.current = null;
      if (!el) return;
      const update = () => {
        const width = el.clientWidth;
        const n = Math.min(
          maxColumns,
          Math.max(1, Math.floor((width + gap) / (minCardWidth + gap))),
        );
        setCols((prev) => (prev === n ? prev : n));
      };
      update();
      const ro = new ResizeObserver(update);
      ro.observe(el);
      roRef.current = ro;
    },
    [minCardWidth, gap, maxColumns],
  );

  // 组件卸载时断开观察，避免泄漏
  useEffect(
    () => () => {
      roRef.current?.disconnect();
      roRef.current = null;
    },
    [],
  );

  return {
    ref: gridRef,
    gridStyle: { gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` } as CSSProperties,
  };
}

const DownloadGlyph = (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
    <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
    <polyline points="7 10 12 15 17 10" />
    <line x1="12" y1="15" x2="12" y2="3" />
  </svg>
);

function AssetCard({
  agent,
  refItem,
  index,
  onPreview,
}: {
  agent: AgentDescriptor;
  refItem: ArtifactRef;
  index: number;
  onPreview: (ref: ArtifactRef) => void;
}) {
  const downloadUrl = agent.providers.artifacts.downloadUrl(refItem);
  const streamUrl = agent.providers.artifacts.streamUrl(refItem);
  const ThumbIcon = moduleIconFor(agent.id);

  return (
    <div className="space-card view-fade-in" style={{ animationDelay: `${index * 0.05}s` }}>
      <div
        className={`space-card-thumb ${THUMB_CLASS[agent.id] ?? 'thumb-video'}`}
        role={streamUrl ? 'button' : undefined}
        tabIndex={streamUrl ? 0 : undefined}
        style={streamUrl ? { cursor: 'pointer' } : undefined}
        onClick={() => {
          if (streamUrl) onPreview(refItem);
        }}
        onKeyDown={(e) => {
          if (streamUrl && (e.key === 'Enter' || e.key === ' ')) {
            e.preventDefault();
            onPreview(refItem);
          }
        }}
      >
        {refItem.mediaType.startsWith('text/html') && streamUrl ? (
          // html 产物：封面用页面实况缩略图（替代渐变色块）
          <HtmlThumb src={streamUrl} />
        ) : refItem.mediaType.startsWith('video/') && streamUrl ? (
          // 视频产物：封面用首帧画面
          <VideoThumb src={streamUrl} />
        ) : (
          <>
            <div className="thumb-deco" />
            <div className="thumb-deco2" />
            <ThumbIcon />
          </>
        )}
        <span className="thumb-type">{thumbTypeLabel(refItem.mediaType)}</span>
      </div>
      <div className="space-card-body">
        <div className="space-card-name" title={refItem.name}>
          {refItem.name}
        </div>
        <div className="space-card-meta">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <circle cx="12" cy="12" r="10" />
            <polyline points="12 6 12 12 16 14" />
          </svg>
          {refItem.finishedAt ? formatSessionTime(refItem.finishedAt) : '—'}
        </div>
        <div className="space-card-footer">
          <span className="space-card-type">{agent.spaceTabLabel}</span>
          {downloadUrl ? (
            <a
              className="space-card-download"
              href={downloadUrl}
              download={refItem.name}
              aria-label={`下载 ${refItem.name}`}
            >
              {DownloadGlyph}
              <span className="dl-text">下载</span>
            </a>
          ) : null}
        </div>
      </div>
    </div>
  );
}

/** 产物预览内容：video → 播放器 / image → 图片 / html → 三端预览。 */
function AssetPreviewBody({
  src,
  mediaType,
  sid,
  turnIndex,
  name,
  onDownload,
}: {
  src: string;
  mediaType: string;
  sid: string;
  turnIndex: number;
  /** 预览标题展示名（产物真实文件名）；缺省回退「第 N 轮产物」。 */
  name?: string;
  onDownload: () => void;
}) {
  if (mediaType.startsWith('video/')) {
    // 16:9 容器：MediaPlayer 内部铺满，stage 负责整体居中
    return (
      <div className="space-preview-video">
        <MediaPlayer src={src} onDownload={onDownload} />
      </div>
    );
  }
  if (mediaType.startsWith('image/')) {
    return <img src={src} alt="产物预览" className="space-preview-image" />;
  }
  if (mediaType.startsWith('text/html')) {
    // 网页预览自带工具栏 / 三端缩放与内部滚动，交给外层 stage 居中即可
    return (
      <div className="space-preview-html">
        <HtmlPreview
          key={turnIndex}
          streamUrl={src}
          sourceUrl={artifactSourceUrl(sid, turnIndex)}
          name={name ?? `第 ${turnIndex + 1} 轮`}
          compact
        />
      </div>
    );
  }
  return (
    <div className="video-placeholder">
      <div className="video-placeholder-title">该产物类型暂不支持内嵌预览</div>
      <div className="video-placeholder-text">请使用「下载」按钮获取文件</div>
    </div>
  );
}

function AgentAssetsTab({
  agent,
  onCount,
}: {
  agent: AgentDescriptor;
  onCount?: (count: number) => void;
}) {
  const { refs, loading, error } = useAgentAssets(agent);
  const [page, setPage] = useState(1);
  const [previewRef, setPreviewRef] = useState<ArtifactRef | null>(null);
  // 目标每行 3 列：min 310 保证 ~1080px 视口也能放下 3 列，max 3 钳制宽屏不再增列，
  // 卡片宽（≥320px）大于高（缩略图 170px + 信息区），整体饱满。
  const { ref: gridRef, gridStyle } = useGridColumns<HTMLDivElement>(310, 24, 3);

  // 聚合完成后回填 tab 计数徽章
  useEffect(() => {
    if (!loading && !error) onCount?.(refs.length);
  }, [loading, error, refs.length, onCount]);

  const totalPages = pageCount(refs.length);
  const safePage = Math.min(page, totalPages);
  const pageRefs = useMemo(() => pageSlice(refs, safePage), [refs, safePage]);
  const previewSrc = previewRef ? agent.providers.artifacts.streamUrl(previewRef) : null;

  if (loading) {
    return (
      <div className="space-empty" role="status">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
          <circle cx="12" cy="12" r="10" />
          <polyline points="12 6 12 12 16 14" />
        </svg>
        <div className="space-empty-text">正在加载{agent.spaceTabLabel}历史记录…</div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="space-empty" role="alert">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
          <circle cx="12" cy="12" r="10" />
          <line x1="12" y1="8" x2="12" y2="12" />
          <line x1="12" y1="16" x2="12.01" y2="16" />
        </svg>
        <div className="space-empty-text">加载失败：{error}</div>
      </div>
    );
  }

  if (refs.length === 0) {
    return (
      <div className="space-empty">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
          <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" />
        </svg>
        <div className="space-empty-text">暂无{agent.spaceTabLabel}历史记录</div>
      </div>
    );
  }

  return (
    <>
      <div className="space-grid" ref={gridRef} style={gridStyle}>
        {pageRefs.map((ref, i) => (
          <AssetCard
            key={`${ref.sessionId}-${ref.turnIndex}`}
            agent={agent}
            refItem={ref}
            index={i}
            onPreview={setPreviewRef}
          />
        ))}
      </div>

      {totalPages > 1 && (
        <div className="space-pagination">
          <button
            type="button"
            className="space-page-btn"
            aria-label="上一页"
            disabled={safePage <= 1}
            onClick={() => setPage(safePage - 1)}
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <polyline points="15 18 9 12 15 6" />
            </svg>
          </button>
          {Array.from({ length: totalPages }, (_, i) => i + 1).map((p) => (
            <button
              key={p}
              type="button"
              className={`space-page-btn${p === safePage ? ' active' : ''}`}
              onClick={() => setPage(p)}
            >
              {p}
            </button>
          ))}
          <button
            type="button"
            className="space-page-btn"
            aria-label="下一页"
            disabled={safePage >= totalPages}
            onClick={() => setPage(safePage + 1)}
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <polyline points="9 18 15 12 9 6" />
            </svg>
          </button>
          <span className="space-page-info">
            共 {refs.length} 条记录，第 {safePage}/{totalPages} 页
          </span>
        </div>
      )}

      {previewRef && previewSrc && (
        <ModalShell
          open
          onClose={() => setPreviewRef(null)}
          ariaLabel={`${thumbTypeLabel(previewRef.mediaType)} 预览`}
          overlayDimClass="bg-black/60"
          overlayPaddingClass="p-8"
          // 白底专属容器类（样式见 spacePage.css），不触碰 ModalShell 默认外观，
          // ConfirmDialog 等其他接入点不受影响
          containerClassName="space-preview-modal"
          containerStyle={{ width: 'min(960px, 100%)', maxHeight: '85vh' }}
          closeOnOverlayClick
        >
          {/* 内容区：水平垂直居中，内容超限时出现纵横滚动条。
              居中由内层 margin:auto 实现而非 flex 对齐：align-items:center
              在内容高于可视区时会向上下两侧对称溢出，溢出到上方的部分
              在滚动容器中永远不可达（顶部工具栏被裁切且滚不回来）。 */}
          <div className="space-preview-stage">
            <div className="space-preview-inner">
              <AssetPreviewBody
                src={previewSrc}
                mediaType={previewRef.mediaType}
                sid={previewRef.sessionId}
                turnIndex={previewRef.turnIndex}
                name={previewRef.name}
                onDownload={() => {
                  const url = agent.providers.artifacts.downloadUrl(previewRef);
                  if (url) window.open(url, '_blank', 'noopener');
                }}
              />
            </div>
          </div>
          {/* 操作栏：固定在弹窗最下方，居中显示 */}
          <div className="space-preview-actions">
            {!previewRef.mediaType.startsWith('video/') && (
              <button
                type="button"
                onClick={() => {
                  const url = agent.providers.artifacts.downloadUrl(previewRef);
                  if (url) window.open(url, '_blank', 'noopener');
                }}
                className="space-preview-btn space-preview-btn-primary"
              >
                下载
              </button>
            )}
            <button
              type="button"
              aria-label="关闭预览"
              onClick={() => setPreviewRef(null)}
              className="space-preview-btn"
            >
              关闭
            </button>
          </div>
        </ModalShell>
      )}
    </>
  );
}

export function SpacePage() {
  // listAgents() 返回模块级常量数组，引用稳定，预取计数的 useEffect 不会重跑死循环。
  const agents = listAgents();
  const showToast = useUiStore((s) => s.showToast);

  // 默认激活第一个能力域 tab（网页原型界面生成助手），并记住用户上次访问的 tab
  const [activeId, setActiveId] = useState<string>(() => {
    const saved = localStorage.getItem(SPACE_TAB_KEY);
    const known = [...agents.map((a) => a.id), SAVED_TAB_ID];
    const fallback = agents.find((a) => !isAgentUnavailable(a.id))?.id ?? agents[0].id;
    if (!saved || !known.includes(saved)) return fallback;
    return isAgentUnavailable(saved) ? fallback : saved;
  });

  /** 切换 tab：暂未开放的能力域（status: 'disabled'，如 drawio / 视频）仅弹提示不切换。 */
  const handleSelectTab = (agentId: string) => {
    if (isAgentUnavailable(agentId)) {
      showToast({ level: 'info', message: UNAVAILABLE_NOTICE });
      return;
    }
    localStorage.setItem(SPACE_TAB_KEY, agentId);
    setActiveId(agentId);
  };
  const isSavedTab = activeId === SAVED_TAB_ID;
  const activeAgent = agents.find((a) => a.id === activeId) ?? agents[0];
  // 已访问 tab 的计数徽章（聚合完成后回填）
  const [counts, setCounts] = useState<Record<string, number>>({});
  const activeAgentId = activeAgent.id;
  const handleCount = useCallback(
    (count: number) =>
      setCounts((prev) => (prev[activeAgentId] === count ? prev : { ...prev, [activeAgentId]: count })),
    [activeAgentId],
  );
  // 「我的收藏」tab 计数（SavedTab 加载/取消收藏后回填）
  const [savedCount, setSavedCount] = useState<number | null>(null);
  const handleSavedCount = useCallback(
    (count: number) => setSavedCount((prev) => (prev === count ? prev : count)),
    [],
  );

  // 进入个人空间即预取全部 tab 徽章（一次请求）：未点开的 tab 也能直接显示数量。
  // 点开后由该域 aggregate 的真实条数覆盖（handleCount），两者统计口径一致
  // （未软删会话中 artifacts 非空的轮次数）。
  useEffect(() => {
    const controller = new AbortController();
    fetchSpaceCounts(controller.signal)
      .then(({ bySessionType, savedCount: saved }) => {
        if (controller.signal.aborted) return;
        setCounts((prev) => {
          const next = { ...prev };
          for (const a of agents) next[a.id] = bySessionType[a.sessionType] ?? 0;
          return next;
        });
        setSavedCount(saved);
      })
      .catch(() => {
        // 预取失败静默降级：徽章留空，点开 tab 后仍由聚合结果照常回填
      });
    return () => controller.abort();
  }, [agents]);

  // tab 栏滚轮横滚监听：挂载时绑定、卸载时解绑（见 TAB_WHEEL_OPTIONS 处注释）。
  // tabs 容器无条件渲染，effect 里直接从 ref 取元素即可。
  const tabsWheelRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const el = tabsWheelRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      if (el.scrollWidth <= el.clientWidth) return;
      // 横向已可滚动（shift+滚轮 / 触控板）时不劫持
      if (e.deltaX !== 0) return;
      e.preventDefault();
      el.scrollLeft += e.deltaY;
    };
    el.addEventListener('wheel', onWheel, TAB_WHEEL_OPTIONS);
    return () => el.removeEventListener('wheel', onWheel);
  }, []);

  return (
    <section className="page-space visible view-fade-in">
      <div className="space-header">
        <div className="space-heading">
          <h1 className="space-title">个人空间</h1>
          <div className="space-subtitle">您在各设计模块中的历史生成记录与产物文件</div>
        </div>
        <div className="space-actions">
          <div className="space-paper-frame">
            <video
              className="space-paper-animation"
              src={`${import.meta.env.BASE_URL}paper-ball.webm`}
              autoPlay
              loop
              muted
              playsInline
              preload="auto"
              tabIndex={-1}
              aria-hidden="true"
            />
          </div>
          <div className="space-save-hint">
            <span className="space-save-warm">温馨提示</span>
            <span className="space-save-body">
              每份产物的保存时间为 <strong>1 个月</strong>
            </span>
          </div>
        </div>
      </div>

      <div
        className="space-tabs"
        role="tablist"
        aria-label="能力域切换"
        ref={tabsWheelRef}
      >
        {agents.map((agent) => {
          const TabIcon = moduleIconFor(agent.id);
          return (
            <button
              key={agent.id}
              type="button"
              role="tab"
              aria-selected={agent.id === activeId}
              className={`space-tab${agent.id === activeId ? ' active' : ''}`}
              onClick={() => handleSelectTab(agent.id)}
            >
              <TabIcon />
              {agent.spaceTabLabel}
              {counts[agent.id] != null && <span className="tab-count">{counts[agent.id]}</span>}
            </button>
          );
        })}
        <button
          type="button"
          role="tab"
          aria-selected={isSavedTab}
          className={`space-tab${isSavedTab ? ' active' : ''}`}
          onClick={() => {
            localStorage.setItem(SPACE_TAB_KEY, SAVED_TAB_ID);
            setActiveId(SAVED_TAB_ID);
          }}
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2" />
          </svg>
          我的收藏
          {savedCount != null && <span className="tab-count">{savedCount}/{SAVED_LIMIT}</span>}
        </button>
      </div>

      {isSavedTab ? (
        <SavedTab onCount={handleSavedCount} />
      ) : (
        <AgentAssetsTab key={activeAgent.id} agent={activeAgent} onCount={handleCount} />
      )}
    </section>
  );
}
