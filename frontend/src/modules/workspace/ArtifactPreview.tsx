// 通用产物预览面板（三技能共用）：video → MediaPlayer / image → 图片 / html → HtmlPreview。
// 默认收起（宽 0）、展开至 50%（min 360px），新产物轮到达由上层 ModuleWorkspacePage
// 自动展开；一个会话多轮产物时提供轮次切换条。

import { artifactStreamUrl, downloadArtifact, saveArtifact } from '../../api/sessions';
import { extractErrorDetail } from '../../api/client';
import { HtmlPreview } from '../../components/Artifact/HtmlPreview';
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
  /** 当前会话已收藏产物的轮次索引（升序；来源后端轮次 saved_at，随历史回显/收藏同步）。 */
  savedTurns: number[];
  /** 收藏成功后的回调（通知上层同步 store，收藏按钮即刻点亮）。 */
  onSaveStateChange: (turnIndex: number, saved: boolean) => void;
}

function Placeholder({ label }: { label: string }) {
  return (
    <div className="video-placeholder">
      <div className="video-placeholder-icon">
        <VideoModuleIcon />
      </div>
      <div className="video-placeholder-title">暂无产物</div>
      <div className="video-placeholder-text">
        在左侧对话中描述你的需求，轮次完成且携带产物时会自动在此{label}
      </div>
    </div>
  );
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
    <div className="video-placeholder">
      <div className="video-placeholder-title">该产物类型暂不支持内嵌预览</div>
      <div className="video-placeholder-text">请使用右上角「下载」按钮获取文件</div>
    </div>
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
  savedTurns,
  onSaveStateChange,
}: ArtifactPreviewProps) {
  const playable = open && sid !== null && activeTurn !== null;
  const isVideo = mediaType.startsWith('video/');
  // html 产物：面板加宽（wide），让等比缩放后的网页预览卡片更大
  const isHtml = mediaType.startsWith('text/html');
  // 收藏态派生自会话 store 的 savedTurns（数据源为后端轮次 saved_at）：
  // 历史回显/重开/切轮次都正确点亮，不在本地缓存一份（曾导致重开丢失收藏态）。
  const saved = activeTurn !== null && savedTurns.includes(activeTurn);
  // 收藏当前轮产物（幂等；后端有每用户收藏上限，409 时提示先清理）
  const handleSave = async () => {
    if (sid === null || activeTurn === null) return;
    try {
      await saveArtifact(sid, activeTurn);
      onSaveStateChange(activeTurn, true);
    } catch (err) {
      window.alert((await extractErrorDetail(err)) || '收藏失败');
    }
  };

  return (
    <aside
      className={`panel-preview${open ? ' expanded' : ''}${isHtml ? ' wide' : ''}`}
      aria-label="产物预览面板"
    >
      <div className="video-preview">
        <div className="video-preview-header">
          <div className="video-preview-title">
            <VideoModuleIcon />
            产物预览
            {/* 仅多轮切换能力域（非文生视频）显示当前轮次小标题 */}
            {showTurnSwitcher && activeTurn !== null && (
              <span className="font-normal text-muted" style={{ fontSize: 12 }}>
                第 {activeTurn + 1} 轮产物
              </span>
            )}
          </div>
          <div className="video-preview-toolbar">
            {playable && (
              <button
                type="button"
                className="btn-video-action"
                onClick={() => void handleSave()}
                aria-label={saved ? '已收藏' : '收藏到个人空间'}
              >
                <svg
                  viewBox="0 0 24 24"
                  fill={saved ? 'currentColor' : 'none'}
                  stroke="currentColor"
                  strokeWidth="2"
                >
                  <polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2" />
                </svg>
                <span className="action-text">{saved ? '已收藏' : '收藏'}</span>
              </button>
            )}
            {playable && (
              <button
                type="button"
                className="btn-video-action"
                onClick={() => downloadArtifact(sid, activeTurn, downloadName(sid, activeTurn, mediaType))}
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                  <polyline points="7 10 12 15 17 10" />
                  <line x1="12" y1="15" x2="12" y2="3" />
                </svg>
                <span className="action-text">下载</span>
              </button>
            )}
            <button type="button" className="btn-video-action" onClick={onClose} aria-label="收起预览">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <line x1="18" y1="6" x2="6" y2="18" />
                <line x1="6" y1="6" x2="18" y2="18" />
              </svg>
              <span className="action-text">收起</span>
            </button>
          </div>
        </div>

        {/* 多轮产物切换条（一个会话多轮产物时提供轮次切换；showTurnSwitcher=false 的
            能力域如文本生成视频只展示当前/最新一轮，不暴露历史轮切换） */}
        {showTurnSwitcher && artifactTurns.length > 1 && (
          <div
            role="tablist"
            aria-label="产物轮次切换"
            className="flex gap-1.5 border-b border-line bg-surface px-4 py-2 overflow-x-auto"
          >
            {artifactTurns.map((turn) => (
              <button
                key={turn}
                type="button"
                role="tab"
                aria-selected={turn === activeTurn}
                className="btn-video-action"
                onClick={() => onSelectTurn(turn)}
                style={
                  turn === activeTurn
                    ? {
                        background: 'color-mix(in srgb, var(--app-accent) 12%, var(--app-surface))',
                        color: 'var(--app-accent)',
                        borderColor: 'var(--app-accent)',
                      }
                    : undefined
                }
              >
                第 {turn + 1} 轮
              </button>
            ))}
          </div>
        )}

        <div className="video-preview-body">
          {playable ? (
            <ArtifactView
              sid={sid}
              turnIndex={activeTurn}
              mediaType={mediaType}
            />
          ) : (
            <Placeholder label={isVideo ? '播放' : '展示'} />
          )}
        </div>
      </div>
    </aside>
  );
}
