// 个人空间（spec design-agent-space）：tab 派生自 AgentRegistry，
// 数据一律经 ArtifactProvider.aggregate 聚合，按能力域展示产物卡片。
//
// 改版要点（change: redesign-frontend-space）：
// - 缩略图由「能力域渐变块」升级为产物真实内容（SVG 直渲 / HTML 快照 / 视频首帧）
// - 新增检索与排序（前端对已加载列表执行，不新增后端参数）
// - 加载态 Skeleton、空态 EmptyState（区分无数据 / 搜索无结果 / 加载失败）
// - 分页改 ellipsis（≤7 个页码按钮）；网格回到纯 CSS auto-fill（删除 JS 测量）

import {
  useCallback,
  useEffect,
  useMemo,
  useState,
} from 'react';
import { HtmlPreview } from '../../components/Artifact/HtmlPreview';
import { ModalShell } from '../../components/Common/ModalShell';
import {
  Badge,
  Button,
  EmptyState,
  SearchInput,
  Select,
  Skeleton,
} from '../../components/ui';
import { listAgents } from '../../platform/registry';
import type { AgentDescriptor, ArtifactRef } from '../../platform/types';
import { moduleIconFor } from '../../shared/moduleIcon';
import { formatSessionTime } from '../../utils/format';
import { MediaPlayer } from '../workspace/MediaPlayer';
import { AssetThumb } from './AssetThumb';
import { pageCount, pageSlice } from './paging';
import { thumbTypeLabel } from './spaceLabels';
import { useAgentAssets } from './useVideoAssets';

/** 记住用户上次访问的 tab（localStorage 持久化）。 */
const SPACE_TAB_KEY = 'design-agent.space.active-tab';

/** 排序方式。 */
type SortKey = 'recent' | 'name';

const SORT_OPTIONS = [
  { value: 'recent', label: '最近完成' },
  { value: 'name', label: '名称 A-Z' },
];

const DownloadGlyph = (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
    <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
    <polyline points="7 10 12 15 17 10" />
    <line x1="12" y1="15" x2="12" y2="3" />
  </svg>
);

/**
 * ellipsis 分页序列：最多 7 项，首末页常驻，间隔 >1 用 '…' 占位。
 * 不导出（避免 react-refresh/only-export-components 告警；仅本文件使用）。
 */
function pageItems(current: number, total: number): Array<number | '…'> {
  if (total <= 7) return Array.from({ length: total }, (_, i) => i + 1);
  const items: Array<number | '…'> = [1];
  const start = Math.max(2, current - 1);
  const end = Math.min(total - 1, current + 1);
  if (start > 2) items.push('…');
  for (let i = start; i <= end; i += 1) items.push(i);
  if (end < total - 1) items.push('…');
  items.push(total);
  return items;
}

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

  return (
    <div className="space-card view-fade-in" style={{ animationDelay: `${index * 0.05}s` }}>
      <div
        className="space-card-thumb-wrap"
        role={streamUrl ? 'button' : undefined}
        tabIndex={streamUrl ? 0 : undefined}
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
        <AssetThumb agent={agent} refItem={refItem} />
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
    return <HtmlPreview key={turnIndex} sid={sid} turnIndex={turnIndex} compact />;
  }
  return (
    <EmptyState
      title="该产物类型暂不支持内嵌预览"
      description="请使用「下载」按钮获取文件"
      action={
        <Button variant="secondary" size="sm" onClick={onDownload}>
          下载
        </Button>
      }
    />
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
  const [keyword, setKeyword] = useState('');
  const [sort, setSort] = useState<SortKey>('recent');
  const [previewRef, setPreviewRef] = useState<ArtifactRef | null>(null);

  // 聚合完成后回填 tab 计数徽章
  useEffect(() => {
    if (!loading && !error) onCount?.(refs.length);
  }, [loading, error, refs.length, onCount]);

  // 检索 + 排序（前端对已加载列表执行；后端列表接口不支持关键词）
  const visible = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    const list = kw
      ? refs.filter((r) => (r.name ?? '').toLowerCase().includes(kw))
      : [...refs];
    if (sort === 'name') {
      list.sort((a, b) => (a.name ?? '').localeCompare(b.name ?? '', 'zh-Hans-CN'));
    } else {
      list.sort((a, b) => +new Date(b.finishedAt ?? 0) - +new Date(a.finishedAt ?? 0));
    }
    return list;
  }, [refs, keyword, sort]);

  // 过滤/排序变化后页码回到第 1 页
  useEffect(() => {
    setPage(1);
  }, [keyword, sort, agent.id]);

  const totalPages = pageCount(visible.length);
  const safePage = Math.min(Math.max(1, page), Math.max(1, totalPages));
  const pageRefs = useMemo(() => pageSlice(visible, safePage), [visible, safePage]);
  const previewSrc = previewRef ? agent.providers.artifacts.streamUrl(previewRef) : null;

  if (loading) {
    return (
      <div className="space-skeletons" role="status" aria-label="加载产物列表">
        {Array.from({ length: 8 }, (_, i) => (
          <div className="space-card" key={i}>
            <Skeleton variant="rect" height={150} />
            <div className="space-card-body">
              <Skeleton variant="text" />
              <Skeleton variant="text" width="40%" />
            </div>
          </div>
        ))}
      </div>
    );
  }

  if (error) {
    return (
      <EmptyState
        role="alert"
        title={`加载失败：${error}`}
        description="请稍后重试，或切换其他分类"
      />
    );
  }

  return (
    <>
      <div className="space-toolbar">
        <SearchInput
          size="sm"
          value={keyword}
          ariaLabel="在当前分类内搜索"
          placeholder="在当前分类内搜索"
          onChange={(e) => setKeyword(e.target.value)}
          onClear={() => setKeyword('')}
        />
        <Select
          value={sort}
          onChange={(v) => setSort(v as SortKey)}
          options={SORT_OPTIONS}
          ariaLabel="排序方式"
          minWidth={140}
        />
        <Badge tone="neutral" size="sm">
          共 {visible.length} 条
        </Badge>
      </div>

      {visible.length === 0 ? (
        keyword.trim() ? (
          <EmptyState
            title={`未找到匹配「${keyword.trim()}」的产物`}
            description="可尝试其他关键词，或切换分类"
            action={
              <Button variant="secondary" size="sm" onClick={() => setKeyword('')}>
                清除搜索
              </Button>
            }
          />
        ) : (
          <EmptyState
            title={`暂无${agent.spaceTabLabel}历史记录`}
            description="在对应模块中完成一轮对话并产出作品后，会出现在这里"
          />
        )
      ) : (
        <div className="space-grid">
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
      )}

      {totalPages > 1 && (
        <div className="space-pagination">
          <Button
            variant="secondary"
            size="sm"
            aria-label="上一页"
            disabled={safePage <= 1}
            onClick={() => setPage(safePage - 1)}
          >
            上一页
          </Button>
          {pageItems(safePage, totalPages).map((item, idx) =>
            item === '…' ? (
              <span key={`gap-${idx}`} className="space-page-gap" aria-hidden="true">
                …
              </span>
            ) : (
              <Button
                key={item}
                variant={item === safePage ? 'primary' : 'secondary'}
                size="sm"
                aria-label={`第 ${item} 页`}
                aria-current={item === safePage ? 'page' : undefined}
                onClick={() => setPage(item)}
              >
                {item}
              </Button>
            ),
          )}
          <Button
            variant="secondary"
            size="sm"
            aria-label="下一页"
            disabled={safePage >= totalPages}
            onClick={() => setPage(safePage + 1)}
          >
            下一页
          </Button>
          <span className="space-page-info">
            第 {safePage}/{totalPages} 页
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
          <div className="preview-modal-header">
            <span className="preview-modal-title" title={previewRef.name}>
              {previewRef.name}
            </span>
            <Badge tone="neutral" size="sm">
              {thumbTypeLabel(previewRef.mediaType)}
            </Badge>
          </div>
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
              <Button
                variant="secondary"
                size="sm"
                onClick={() => {
                  const url = agent.providers.artifacts.downloadUrl(previewRef);
                  if (url) window.open(url, '_blank', 'noopener');
                }}
              >
                下载
              </Button>
            )}
            <Button variant="ghost" size="sm" onClick={() => setPreviewRef(null)}>
              关闭
            </Button>
          </div>
        </ModalShell>
      )}
    </>
  );
}

export function SpacePage() {
  const agents = listAgents();
  // 默认激活第一个能力域 tab，并记住用户上次访问的 tab
  const [activeId, setActiveId] = useState<string>(() => {
    const saved = localStorage.getItem(SPACE_TAB_KEY);
    return saved && agents.some((a) => a.id === saved) ? saved : agents[0].id;
  });
  const activeAgent = agents.find((a) => a.id === activeId) ?? agents[0];
  // 已访问 tab 的计数徽章（聚合完成后回填）
  const [counts, setCounts] = useState<Record<string, number>>({});
  const activeAgentId = activeAgent.id;
  const handleCount = useCallback(
    (count: number) =>
      setCounts((prev) =>
        prev[activeAgentId] === count ? prev : { ...prev, [activeAgentId]: count },
      ),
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
              aria-selected={agent.id === activeAgent.id}
              className={`space-tab${agent.id === activeAgent.id ? ' active' : ''}`}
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
      </div>

      <AgentAssetsTab key={activeAgent.id} agent={activeAgent} onCount={handleCount} />
    </section>
  );
}
