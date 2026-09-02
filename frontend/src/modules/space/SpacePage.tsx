// 个人空间（spec design-agent-space）：tab 派生自 AgentRegistry，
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
import { listAgents } from '../../platform/registry';
import type { AgentDescriptor, ArtifactRef } from '../../platform/types';
import { moduleIconFor } from '../../shared/moduleIcon';
import { formatSessionTime } from '../../utils/format';
import { MediaPlayer } from '../workspace/MediaPlayer';
import { SavedTab } from './SavedTab';
import { pageCount, pageSlice } from './paging';
import { thumbTypeLabel } from './spaceLabels';
import { useAgentAssets } from './useVideoAssets';

/** 收藏分区 tab id（不属于任何能力域 agent）。 */
const SAVED_TAB_ID = 'saved';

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
function useGridColumns<T extends HTMLElement>(minCardWidth: number, gap: number) {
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
        const n = Math.max(1, Math.floor((width + gap) / (minCardWidth + gap)));
        setCols((prev) => (prev === n ? prev : n));
      };
      update();
      const ro = new ResizeObserver(update);
      ro.observe(el);
      roRef.current = ro;
    },
    [minCardWidth, gap],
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
        <div className="thumb-deco" />
        <div className="thumb-deco2" />
        <ThumbIcon />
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
  onDownload,
}: {
  src: string;
  mediaType: string;
  sid: string;
  turnIndex: number;
  onDownload: () => void;
}) {
  if (mediaType.startsWith('video/')) {
    return <MediaPlayer src={src} onDownload={onDownload} />;
  }
  if (mediaType.startsWith('image/')) {
    return (
      <div className="flex h-full w-full items-center justify-center overflow-auto bg-black/10 p-4">
        <img src={src} alt="产物预览" className="max-h-full max-w-full object-contain" />
      </div>
    );
  }
  if (mediaType.startsWith('text/html')) {
    // 网页预览按内容等比伸缩，弹窗内需限高并允许滚动
    return (
      <div className="max-h-[70vh] w-full overflow-auto">
        <HtmlPreview key={turnIndex} sid={sid} turnIndex={turnIndex} compact />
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
  const { ref: gridRef, gridStyle } = useGridColumns<HTMLDivElement>(160, 12);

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
          containerClassName=""
          containerStyle={{ width: 'min(960px, 100%)' }}
          closeOnOverlayClick
        >
          <AssetPreviewBody
            src={previewSrc}
            mediaType={previewRef.mediaType}
            sid={previewRef.sessionId}
            turnIndex={previewRef.turnIndex}
            onDownload={() => {
              const url = agent.providers.artifacts.downloadUrl(previewRef);
              if (url) window.open(url, '_blank', 'noopener');
            }}
          />
          <div className="mt-3 flex items-center justify-center gap-3">
            {!previewRef.mediaType.startsWith('video/') && (
              <button
                type="button"
                onClick={() => {
                  const url = agent.providers.artifacts.downloadUrl(previewRef);
                  if (url) window.open(url, '_blank', 'noopener');
                }}
                className="preview-modal-close rounded-lg border border-white/40 px-4 py-1.5 text-sm text-white hover:bg-white/10"
              >
                下载
              </button>
            )}
            <button
              type="button"
              aria-label="关闭预览"
              onClick={() => setPreviewRef(null)}
              className="preview-modal-close rounded-lg border border-white/40 px-4 py-1.5 text-sm text-white hover:bg-white/10"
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
  const agents = listAgents();
  // 默认激活第一个能力域 tab（原型页面设计），并记住用户上次访问的 tab
  const [activeId, setActiveId] = useState<string>(() => {
    const saved = localStorage.getItem(SPACE_TAB_KEY);
    const known = [...agents.map((a) => a.id), SAVED_TAB_ID];
    return saved && known.includes(saved) ? saved : agents[0].id;
  });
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

  return (
    <section className="page-space visible view-fade-in">
      <div className="space-header">
        <h1 className="space-title">个人空间</h1>
        <div className="space-subtitle">您在各设计模块中的历史生成记录与产物文件</div>
      </div>

      <div className="space-tabs" role="tablist" aria-label="能力域切换">
        {agents.map((agent) => {
          const TabIcon = moduleIconFor(agent.id);
          return (
            <button
              key={agent.id}
              type="button"
              role="tab"
              aria-selected={agent.id === activeId}
              className={`space-tab${agent.id === activeId ? ' active' : ''}`}
              onClick={() => {
                localStorage.setItem(SPACE_TAB_KEY, agent.id);
                setActiveId(agent.id);
              }}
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
        </button>
      </div>

      {isSavedTab ? (
        <SavedTab />
      ) : (
        <AgentAssetsTab key={activeAgent.id} agent={activeAgent} onCount={handleCount} />
      )}
    </section>
  );
}
