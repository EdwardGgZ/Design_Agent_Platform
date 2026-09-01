// 个人空间卡片缩略图：按媒体类型渲染产物真实内容（SVG 直渲 / HTML 快照 / 视频首帧）。
// 任一类型加载失败或类型不支持 → 回退为"能力域渐变块 + 模块图标"，不出现破图。
//
// 性能护栏：HTML 快照 iframe 同屏上限 12（超出渲染渐变块）；
//          若实测卡顿，可将 IFRAME_BUDGET 调为 0 整体关闭快照（见 change design D2）。

import { useEffect, useState } from 'react';
import type { AgentDescriptor, ArtifactRef } from '../../platform/types';
import { moduleIconFor } from '../../shared/moduleIcon';

/** 同屏 HTML 快照 iframe 预算（保守初值，实测后可调整）。 */
const IFRAME_BUDGET = 12;
let iframeUsed = 0;

function acquireIframeSlot(): boolean {
  if (iframeUsed >= IFRAME_BUDGET) return false;
  iframeUsed += 1;
  return true;
}

function releaseIframeSlot(): void {
  iframeUsed = Math.max(0, iframeUsed - 1);
}

export interface AssetThumbProps {
  agent: AgentDescriptor;
  refItem: ArtifactRef;
}

export function AssetThumb({ agent, refItem }: AssetThumbProps) {
  const streamUrl = agent.providers.artifacts.streamUrl(refItem);
  const [failed, setFailed] = useState(false);
  const [iframeAllowed, setIframeAllowed] = useState(false);
  const kind =
    refItem.mediaType.startsWith('image/') || refItem.mediaType === 'image/svg+xml'
      ? 'image'
      : refItem.mediaType.startsWith('video/')
        ? 'video'
        : refItem.mediaType.startsWith('text/html')
          ? 'html'
          : 'other';

  // HTML 快照占额：挂载时申请、卸载时释放，保证同屏 iframe 不超预算
  useEffect(() => {
    if (kind !== 'html' || !streamUrl) return;
    const ok = acquireIframeSlot();
    setIframeAllowed(ok);
    return () => {
      if (ok) releaseIframeSlot();
    };
  }, [kind, streamUrl]);

  const FallbackIcon = moduleIconFor(agent.id);
  const fallback = (key: string) => (
    <div key={key} className={`space-card-thumb ${THUMB_CLASS[agent.id] ?? 'thumb-video'}`}>
      <FallbackIcon />
    </div>
  );

  if (!streamUrl || failed || kind === 'other') return fallback('fb-other');

  if (kind === 'image') {
    return (
      <div className="space-card-thumb space-card-thumb--content">
        <img
          src={streamUrl}
          alt={refItem.name}
          loading="lazy"
          onError={() => setFailed(true)}
          className="max-h-full max-w-full object-contain"
        />
      </div>
    );
  }

  if (kind === 'video') {
    return (
      <div className="space-card-thumb space-card-thumb--content">
        <video
          src={`${streamUrl}#t=0.1`}
          preload="metadata"
          muted
          playsInline
          onError={() => setFailed(true)}
          className="h-full w-full object-contain"
        />
      </div>
    );
  }

  // text/html：缩放快照（禁脚本、不可交互）
  if (!iframeAllowed) return fallback('fb-budget');
  return (
    <div className="space-card-thumb space-card-thumb--content">
      <div className="thumb-snapshot">
        <iframe
          src={streamUrl}
          title={refItem.name}
          loading="lazy"
          sandbox="allow-same-origin"
          onError={() => setFailed(true)}
        />
      </div>
    </div>
  );
}

/** agent.id → 缩略图渐变类（thumb-ui/thumb-drawio/thumb-video）。 */
const THUMB_CLASS: Record<string, string> = {
  'ui-prototype': 'thumb-ui',
  'drawio-diagram': 'thumb-drawio',
  'video-generation': 'thumb-video',
};
