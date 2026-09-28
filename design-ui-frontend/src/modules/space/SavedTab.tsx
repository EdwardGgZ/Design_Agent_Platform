// 个人空间「我的收藏」分区（方案 A）：收藏产物按能力域分组展示。
// 收藏存于专用桶（长期保存，独立于会话产物的一月清理），预览/下载走收藏
// 专用接口。数据按 skill（会话类型）归属到 AgentRegistry 的能力域分组，
// 每组复用该模块的图标与缩略图配色，便于一眼识别产物来源模块。
// 每用户收藏有数量上限（默认 50）。
//
// 本应用是单能力域的独立前端（/design_ui/），列表只显示**本应用承载的能力域**
// 的收藏（见 OWN_SKILLS）；drawio / 视频已拆到主前端，它们的收藏在这里既没有
// tab、也拿不到组名与封面，混进列表只会落进「其他作品」。
// 注意区分两个口径：**列表**按域过滤，而**配额**（tab 徽章 x/50 与达上限提示）
// 计的是全部收藏 —— saved_artifacts_limit 在后端是全局的，不分明。
// 故 items 始终保存全量，过滤只发生在渲染层（visible）。

import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  downloadSavedArtifact,
  listSavedArtifacts,
  savedArtifactStreamUrl,
  savedArtifactUrl,
  unsaveArtifact,
} from '../../api/sessions';
import { extractErrorDetail } from '../../api/client';
import { HtmlPreview } from '../../components/Artifact/HtmlPreview';
import { ModalShell } from '../../components/Common/ModalShell';
import { listAgents } from '../../platform/registry';
import type { AgentDescriptor } from '../../platform/types';
import { moduleIconFor } from '../../shared/moduleIcon';
import { useConversationStore } from '../../store/conversationStore';
import type { SavedArtifact } from '../../types/api';
import { formatSessionTime } from '../../utils/format';
import { MediaPlayer } from '../workspace/MediaPlayer';
import { HtmlThumb } from './HtmlThumb';
import { VideoThumb } from './VideoThumb';

/** 收藏数量上限展示文案（与后端 saved_artifacts_limit 一致）。 */
const SAVED_LIMIT = 50;

/** 本应用承载的能力域（注册表派生，不硬编码字符串）：只有归属其中之一的收藏
 *  才进列表。主前端那边三个域都在册，所以那边天然不过滤。
 *  显式 Set<string>：item.skill 是 string，而 AgentDescriptor.sessionType 是
 *  SessionType 字面量联合 —— 不写类型参数则 .has(string) 过不了类型检查。 */
const OWN_SKILLS = new Set<string>(listAgents().map((a) => a.sessionType));

const KIND_LABEL: Record<string, string> = {
  html: '网页',
  video: '视频',
  drawio: '流程图',
  other: '作品',
};

/** kind → 缩略图角标（HTML/SVG/MP4，与历史 tab 的 thumb-type 风格一致）。 */
const KIND_BADGE: Record<string, string> = {
  html: 'HTML',
  video: 'MP4',
  drawio: 'SVG',
  other: 'FILE',
};

/** agent.id → 缩略图渐变类（与 AgentAssetsTab 的 THUMB_CLASS 对齐）。 */
const THUMB_CLASS: Record<string, string> = {
  'ui-prototype': 'thumb-ui',
};

/** 技能归属未知的收藏（历史/未来技能）单独成组兜底，避免丢弃。 */
function groupSaved(
  items: SavedArtifact[],
): { agent: AgentDescriptor | null; items: SavedArtifact[] }[] {
  const bySkill = new Map(listAgents().map((a) => [a.sessionType, a]));
  const buckets = new Map<string, { agent: AgentDescriptor | null; items: SavedArtifact[] }>();
  for (const it of items) {
    const agent = bySkill.get(it.skill) ?? null;
    const key = agent?.id ?? '__other__';
    let bucket = buckets.get(key);
    if (!bucket) {
      bucket = { agent, items: [] };
      buckets.set(key, bucket);
    }
    bucket.items.push(it);
  }
  // 顺序：注册表能力域顺序在前，「其他」兜底组最后
  const ordered: { agent: AgentDescriptor | null; items: SavedArtifact[] }[] = [];
  for (const agent of listAgents()) {
    const bucket = buckets.get(agent.id);
    if (bucket) ordered.push(bucket);
  }
  const other = buckets.get('__other__');
  if (other) ordered.push(other);
  return ordered;
}

function SavedCard({
  item,
  agent,
  onPreview,
  onUnsaved,
}: {
  item: SavedArtifact;
  agent: AgentDescriptor | null;
  onPreview: (item: SavedArtifact) => void;
  onUnsaved: (item: SavedArtifact) => void;
}) {
  const kind = KIND_LABEL[item.kind] ?? '作品';
  const badge = KIND_BADGE[item.kind] ?? 'FILE';
  const thumbClass = agent ? (THUMB_CLASS[agent.id] ?? 'thumb-ui') : 'thumb-video';
  const ThumbIcon = agent ? moduleIconFor(agent.id) : null;
  const typeLabel = agent?.spaceTabLabel ?? kind;
  return (
    <div className="space-card view-fade-in">
      <div
        className={`space-card-thumb ${thumbClass}`}
        role="button"
        tabIndex={0}
        style={{ cursor: 'pointer' }}
        onClick={() => onPreview(item)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            onPreview(item);
          }
        }}
      >
        {item.kind === 'html' ? (
          // html 产物：封面用页面实况缩略图（替代渐变色块）
          <HtmlThumb src={savedArtifactStreamUrl(item.conversation_id, item.turn_index)} />
        ) : item.kind === 'video' ? (
          // 视频产物：封面用首帧画面
          <VideoThumb src={savedArtifactStreamUrl(item.conversation_id, item.turn_index)} />
        ) : (
          <>
            <div className="thumb-deco" />
            <div className="thumb-deco2" />
            {ThumbIcon ? <ThumbIcon /> : null}
          </>
        )}
        <span className="thumb-type">{badge}</span>
      </div>
      <div className="space-card-body">
        <div className="space-card-name" title={item.filename ?? typeLabel}>
          {item.filename ?? typeLabel}
        </div>
        <div className="space-card-meta">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <circle cx="12" cy="12" r="10" />
            <polyline points="12 6 12 12 16 14" />
          </svg>
          <span title={item.finished_at ? '作品完成时间' : '收藏时间'}>
            {formatSessionTime(item.finished_at ?? item.saved_at)}
          </span>
        </div>
        <div className="space-card-footer">
          <span className="space-card-type">{typeLabel}</span>
          <div className="flex items-center gap-2">
            <a
              className="space-card-download"
              href={savedArtifactStreamUrl(item.conversation_id, item.turn_index)}
              download={item.filename ?? undefined}
              aria-label={`下载 ${item.filename ?? typeLabel}`}
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                <polyline points="7 10 12 15 17 10" />
                <line x1="12" y1="15" x2="12" y2="3" />
              </svg>
              <span className="dl-text">下载</span>
            </a>
            <button
              type="button"
              className="space-card-download"
              aria-label="取消收藏"
              onClick={() => onUnsaved(item)}
            >
              <span className="dl-text">取消收藏</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

/** 单组：能力域标题 + 计数 + 该组收藏卡片网格。 */
function SavedGroup({
  group,
  onPreview,
  onUnsaved,
}: {
  group: { agent: AgentDescriptor | null; items: SavedArtifact[] };
  onPreview: (item: SavedArtifact) => void;
  onUnsaved: (item: SavedArtifact) => void;
}) {
  const { agent, items } = group;
  const label = agent?.spaceTabLabel ?? '其他作品';
  const Icon = agent ? moduleIconFor(agent.id) : null;
  return (
    <div className="space-group">
      <div className="space-group-head">
        {Icon ? <Icon /> : null}
        <span className="space-group-title">{label}</span>
        <span className="space-group-count">{items.length}</span>
      </div>
      <div className="space-grid">
        {items.map((item) => (
          <SavedCard
            key={`${item.conversation_id}-${item.turn_index}`}
            item={item}
            agent={agent}
            onPreview={onPreview}
            onUnsaved={(it) => void onUnsaved(it)}
          />
        ))}
      </div>
    </div>
  );
}

export function SavedTab({ onCount }: { onCount?: (count: number) => void }) {
  const [items, setItems] = useState<SavedArtifact[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [previewItem, setPreviewItem] = useState<SavedArtifact | null>(null);

  // 数量回填到「我的收藏」tab 徽章（加载完成与取消收藏后同步）
  useEffect(() => {
    if (!loading && !error) onCount?.(items.length);
  }, [loading, error, items.length, onCount]);

  const reload = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const resp = await listSavedArtifacts({ limit: 200 });
      setItems(resp.items);
    } catch (err) {
      setError((await extractErrorDetail(err)) || '加载收藏列表失败');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  // 渲染用的子集：只留本应用能力域的收藏。items 保持全量 —— 上面 onCount 与
  // 下方达上限提示用的都是配额口径（全部收藏 / saved_artifacts_limit）。
  const visible = useMemo(() => items.filter((it) => OWN_SKILLS.has(it.skill)), [items]);
  const groups = useMemo(() => groupSaved(visible), [visible]);

  const handleUnsaved = useCallback(
    async (item: SavedArtifact) => {
      try {
        await unsaveArtifact(item.conversation_id, item.turn_index);
        // 若对应会话正处于打开/已回显状态（store 中存在），同步清除其收藏标记，
        // 返回工作台后该轮收藏按钮立即变灰（无需重进会话）。
        const conversations = useConversationStore.getState().conversations;
        if (conversations[item.conversation_id]) {
          useConversationStore
            .getState()
            .setTurnSaved(item.conversation_id, item.turn_index, false);
        }
        setItems((prev) =>
          prev.filter(
            (it) =>
              !(it.conversation_id === item.conversation_id && it.turn_index === item.turn_index),
          ),
        );
      } catch (err) {
        setError((await extractErrorDetail(err)) || '取消收藏失败');
      }
    },
    [],
  );

  if (loading) {
    return (
      <div className="space-empty" role="status">
        <div className="space-empty-text">正在加载收藏记录…</div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="space-empty" role="alert">
        <div className="space-empty-text">加载失败：{error}</div>
      </div>
    );
  }

  return (
    <>
      {/* 收藏数量已回填到「我的收藏」tab 徽章；仅在达上限时提示（居中 + 感叹号） */}
      {items.length >= SAVED_LIMIT && (
        <div className="space-limit-hint" role="alert">
          <svg
            viewBox="0 0 24 24"
            width="16"
            height="16"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            style={{ display: 'block', overflow: 'visible', flex: 'none' }}
            aria-hidden
          >
            <circle cx="12" cy="12" r="10" />
            <line x1="12" y1="8" x2="12" y2="12" />
            <line x1="12" y1="16" x2="12.01" y2="16" />
          </svg>
          已达收藏上限（{SAVED_LIMIT}），请先取消部分收藏
        </div>
      )}
      {visible.length === 0 ? (
        <div className="space-empty">
          <div className="space-empty-text">暂无收藏，可在工作台产物预览中收藏作品</div>
        </div>
      ) : (
        <div className="space-groups">
          {groups.map((group) => {
            const key = group.agent?.id ?? '__other__';
            return (
              <SavedGroup
                key={key}
                group={group}
                onPreview={setPreviewItem}
                onUnsaved={(it) => void handleUnsaved(it)}
              />
            );
          })}
        </div>
      )}

      {previewItem && (
        <ModalShell
          open
          onClose={() => setPreviewItem(null)}
          ariaLabel={`${previewItem.filename ?? '收藏作品'} 预览`}
          overlayDimClass="bg-black/60"
          overlayPaddingClass="p-8"
          // 白底容器 + stage/inner/actions 结构与历史 tab 预览完全一致，
          // 样式见 spacePage.css（不触碰 ModalShell 其它接入点）
          containerClassName="space-preview-modal"
          containerStyle={{ width: 'min(960px, 100%)', maxHeight: '85vh' }}
          closeOnOverlayClick
        >
          <div className="space-preview-stage">
            <div className="space-preview-inner">
              {previewItem.kind === 'video' ? (
                <div className="space-preview-video">
                  <MediaPlayer
                    src={savedArtifactStreamUrl(
                      previewItem.conversation_id,
                      previewItem.turn_index,
                    )}
                    onDownload={() =>
                      downloadSavedArtifact(
                        previewItem.conversation_id,
                        previewItem.turn_index,
                        previewItem.filename ?? undefined,
                      )
                    }
                  />
                </div>
              ) : previewItem.kind === 'html' ? (
                // 与历史 tab 同源：三端设备切换 + 源码视图。
                // 地址 MUST 走收藏桶专用接口（会话删除/产物裁剪后仍可预览），
                // 故显式传入 streamUrl/sourceUrl 覆盖组件内的默认拼法。
                <div className="space-preview-html">
                  <HtmlPreview
                    key={`${previewItem.conversation_id}-${previewItem.turn_index}`}
                    compact
                    name={previewItem.filename ?? undefined}
                    streamUrl={savedArtifactStreamUrl(
                      previewItem.conversation_id,
                      previewItem.turn_index,
                    )}
                    sourceUrl={savedArtifactUrl(
                      previewItem.conversation_id,
                      previewItem.turn_index,
                      'source',
                    )}
                  />
                </div>
              ) : (
                <img
                  src={savedArtifactStreamUrl(previewItem.conversation_id, previewItem.turn_index)}
                  alt={previewItem.filename ?? '收藏预览'}
                  className="space-preview-image"
                />
              )}
            </div>
          </div>
          <div className="space-preview-actions">
            <button
              type="button"
              onClick={() =>
                downloadSavedArtifact(
                  previewItem.conversation_id,
                  previewItem.turn_index,
                  previewItem.filename ?? undefined,
                )
              }
              className="space-preview-btn space-preview-btn-primary"
            >
              下载
            </button>
            <button
              type="button"
              aria-label="关闭预览"
              onClick={() => setPreviewItem(null)}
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
