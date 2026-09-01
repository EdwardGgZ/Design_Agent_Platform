// 通用产物预览面板（三技能共用）：video → MediaPlayer / image → 图片 / html → HtmlPreview。
// 默认收起（宽 0）、展开至 50%（min 360px）；一个会话多轮产物时提供轮次切换条。
//
// 改版要点（change: redesign-frontend-workspace）：
// - 头部「预览 / 源码」视图分区（SegmentedControl），源码复用 artifactSourceUrl
// - 多轮切换由按钮拼装改为 Tabs（pill），移除内联 color-mix 选中态
// - 空态改用 EmptyState；操作按钮改用 IconButton + Tooltip

import { useEffect, useState } from 'react';
import { Download, X } from 'lucide-react';
import { artifactSourceUrl, artifactStreamUrl, downloadArtifact } from '../../api/sessions';
import { HtmlPreview } from '../../components/Artifact/HtmlPreview';
import { EmptyState, IconButton, SegmentedControl, Skeleton, Tabs, Tooltip } from '../../components/ui';
import { VideoModuleIcon } from '../../shared/icons';
import { MediaPlayer } from './MediaPlayer';

export interface ArtifactPreviewProps {
  open: boolean;
  onClose: () => void;
  sid: string | null;
  /** 当前会话携带产物的轮次索引（升序）。 */
  artifactTurns: number[];
  /** 预览面板正在播放的轮次；null 时展示占位。 */
  activeTurn: number | null;
  onSelectTurn: (turnIndex: number) => void;
  /** 产物媒体类型（由 AgentRegistry 派生，如 video/mp4 / text/html / image/svg+xml）。 */
  mediaType: string;
  /** 是否展示多轮产物切换条（false → 仅播放当前/最新轮）。默认 true。 */
  showTurnSwitcher?: boolean;
}

/** 按媒体类型渲染产物内容（video 播放器 / image 图片 / html 三端预览 / 其余下载占位）。 */
function ArtifactView({
  sid,
  turnIndex,
  mediaType,
}: {
  sid: string;
  turnIndex: number;
  mediaType: string;
}) {
  if (mediaType.startsWith('video/')) {
    // 下载统一由面板头部按钮触发（MediaPlayer 内嵌下载仅对视频有意义）
    return <MediaPlayer key={turnIndex} src={artifactStreamUrl(sid, turnIndex)} />;
  }
  if (mediaType.startsWith('image/')) {
    return (
      <div className="flex h-full w-full items-center justify-center overflow-auto bg-black/10 p-4">
        <img
          src={artifactStreamUrl(sid, turnIndex)}
          alt="产物预览"
          className="max-h-full max-w-full object-contain"
        />
      </div>
    );
  }
  if (mediaType.startsWith('text/html')) {
    // html 产物：三端设备切换 + 源码查看（与消息内嵌 HtmlPreview 同源，compact 撑满面板）
    return <HtmlPreview key={turnIndex} sid={sid} turnIndex={turnIndex} compact />;
  }
  return (
    <EmptyState
      compact
      title="该产物类型暂不支持内嵌预览"
      description="请使用头部「下载」按钮获取文件"
    />
  );
}

/** 按媒体类型取下载默认文件名（video 沿用 sid_turn 命名，其余用产物语义名）。 */
function downloadName(sid: string, turnIndex: number, mediaType: string): string {
  const ext =
    mediaType === 'text/html'
      ? 'html'
      : mediaType.startsWith('image/')
        ? mediaType.slice('image/'.length).replace('svg+xml', 'svg')
        : mediaType.startsWith('video/')
          ? mediaType.slice('video/'.length).replace('mp4', 'mp4')
          : 'bin';
  return `${sid.slice(0, 8)}_turn${turnIndex}.${ext}`;
}

export function ArtifactPreview({
  open,
  onClose,
  sid,
  artifactTurns,
  activeTurn,
  onSelectTurn,
  mediaType,
  showTurnSwitcher = true,
}: ArtifactPreviewProps) {
  const playable = open && sid !== null && activeTurn !== null;
  const sourceSupported = mediaType.startsWith('text/html');
  const [view, setView] = useState<'preview' | 'source'>('preview');
  const [sourceText, setSourceText] = useState<string | null>(null);
  const [sourceLoading, setSourceLoading] = useState(false);

  // 源码视图：仅 html 产物可用（mode=source 返回文本）
  useEffect(() => {
    if (view !== 'source' || !playable || !sourceSupported || sid === null || activeTurn === null) {
      return;
    }
    let cancelled = false;
    setSourceLoading(true);
    fetch(artifactSourceUrl(sid, activeTurn))
      .then((r) => r.text())
      .then((t) => {
        if (!cancelled) setSourceText(t);
      })
      .catch(() => {
        if (!cancelled) setSourceText(null);
      })
      .finally(() => {
        if (!cancelled) setSourceLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [view, playable, sourceSupported, sid, activeTurn]);

  return (
    <aside className={`panel-preview${open ? ' expanded' : ''}`} aria-label="产物预览面板">
      <div className="video-preview">
        <div className="video-preview-header">
          <div className="video-preview-title">
            <VideoModuleIcon />
            产物预览
            {showTurnSwitcher && activeTurn !== null && (
              <span className="font-normal text-muted" style={{ fontSize: 12 }}>
                第 {activeTurn + 1} 轮产物
              </span>
            )}
          </div>
          <SegmentedControl
            ariaLabel="产物视图"
            value={view}
            onChange={(key) => setView(key as 'preview' | 'source')}
            items={[
              { key: 'preview', label: '预览' },
              { key: 'source', label: '源码', disabled: !sourceSupported },
            ]}
          />
          <div className="video-preview-toolbar">
            {playable && (
              <Tooltip content="下载产物">
                <IconButton
                  label="下载产物"
                  icon={<Download size={16} />}
                  onClick={() =>
                    sid &&
                    activeTurn !== null &&
                    downloadArtifact(sid, activeTurn, downloadName(sid, activeTurn, mediaType))
                  }
                />
              </Tooltip>
            )}
            <Tooltip content="收起预览">
              <IconButton label="收起预览" icon={<X size={16} />} onClick={onClose} />
            </Tooltip>
          </div>
        </div>

        {/* 多轮产物切换条（showTurnSwitcher=false 的能力域如文本生成视频不展示） */}
        {showTurnSwitcher && artifactTurns.length > 1 && (
          <div className="preview-turns">
            <Tabs
              variant="pill"
              ariaLabel="产物轮次切换"
              value={activeTurn === null ? '' : String(activeTurn)}
              onChange={(key) => onSelectTurn(Number(key))}
              items={artifactTurns.map((turn) => ({
                key: String(turn),
                label: `第 ${turn + 1} 轮`,
              }))}
            />
          </div>
        )}

        <div className="video-preview-body">
          {!playable ? (
            <EmptyState
              compact
              icon={<VideoModuleIcon />}
              title="暂无产物"
              description="在左侧对话中描述需求，轮次完成且携带产物时会在此展示"
            />
          ) : view === 'source' && sourceSupported ? (
            sourceLoading ? (
              <div className="p-4">
                <Skeleton variant="rect" height={200} />
              </div>
            ) : (
              <pre className="artifact-source">{sourceText ?? '源码加载失败'}</pre>
            )
          ) : (
            <ArtifactView sid={sid} turnIndex={activeTurn} mediaType={mediaType} />
          )}
        </div>
      </div>
    </aside>
  );
}
