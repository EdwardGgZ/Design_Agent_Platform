// 消息内嵌产物卡片（按能力域分派）：video → VideoPlayer / image → ImagePreview /
// html → 紧凑缩略卡（点击展开右栏详情预览，详见 HtmlArtifactCard）。
// 媒体类型由 AgentRegistry.artifactMediaTypes 派生，三技能模块各用各的预览组件。

import type { ReactElement } from 'react';
import { artifactStreamUrl } from '../../api/sessions';
import { DownloadButton } from './DownloadButton';
import { ImagePreview } from './ImagePreview';
import { VideoPlayer } from './VideoPlayer';

export interface ArtifactCardProps {
  sid: string;
  turnIndex: number;
  /** 产物媒体类型（默认 video/mp4，由上层按能力域派生）。 */
  mediaType?: string;
  /** 点击卡片展开右栏详情预览（html 缩略卡专用；缺省回退完整内嵌预览）。 */
  onOpen?: (turnIndex: number) => void;
}

/**
 * html 产物缩略卡：静态小窗预览 + 「在右侧打开」入口。
 * 对话栏只保留一张卡片（大预览的设备切换/源码/下载都在右栏详情面板），
 * iframe 设 pointer-events-none 使整卡可点击，避免缩略图劫持交互。
 */
function HtmlArtifactCard({
  sid,
  turnIndex,
  onOpen,
}: {
  sid: string;
  turnIndex: number;
  onOpen?: (turnIndex: number) => void;
}) {
  const src = artifactStreamUrl(sid, turnIndex);
  const body = (
    <>
      <div className="pointer-events-none h-44 w-full overflow-hidden bg-white">
        <iframe
          title="产物缩略预览"
          src={src}
          tabIndex={-1}
          className="h-full w-full border-0"
          sandbox="allow-scripts allow-same-origin"
        />
      </div>
      <div className="border-line flex items-center justify-between border-t px-3 py-2">
        <span className="text-muted text-xs">网页原型 · 第 {turnIndex + 1} 轮</span>
        <span className="text-accent group-hover:underline text-xs">在右侧打开预览 →</span>
      </div>
    </>
  );

  if (onOpen) {
    return (
      <div className="group border-line bg-raised mt-2 overflow-hidden rounded-lg border">
        <button
          type="button"
          onClick={() => onOpen(turnIndex)}
          className="block w-full text-left"
          aria-label={`展开第 ${turnIndex + 1} 轮产物预览`}
          data-testid="artifact-card-open"
        >
          {body}
        </button>
      </div>
    );
  }
  // 无展开回调（如测试/独立嵌入场景）：退回完整内嵌预览
  return (
    <div className="border-line bg-raised mt-2 overflow-hidden rounded-lg border">{body}</div>
  );
}

export function ArtifactCard({ sid, turnIndex, mediaType, onOpen }: ArtifactCardProps): ReactElement {
  if (mediaType?.startsWith('video/')) {
    return <VideoPlayer sid={sid} turnIndex={turnIndex} />;
  }
  if (mediaType?.startsWith('image/')) {
    return <ImagePreview sid={sid} turnIndex={turnIndex} />;
  }
  if (mediaType?.startsWith('text/html')) {
    return <HtmlArtifactCard sid={sid} turnIndex={turnIndex} onOpen={onOpen} />;
  }
  // 未知媒体类型兜底：仅提供下载
  return (
    <div className="border-line bg-raised mt-2 flex items-center justify-between rounded-lg border px-3 py-2">
      <span className="text-muted text-xs">该产物类型暂不支持内嵌预览</span>
      <DownloadButton sid={sid} turnIndex={turnIndex} />
    </div>
  );
}
