// 视频产物播放器（文本生成视频域）：走 ?mode=stream 服务端流式（支持 Range），
// 避免 S3 302 重定向的 CORS 问题。图片 / html 产物分别由 ImagePreview / HtmlPreview 承担。

import { artifactStreamUrl } from '../../api/sessions';
import { DownloadButton } from './DownloadButton';

export function VideoPlayer({ sid, turnIndex }: { sid: string; turnIndex: number }) {
  const src = artifactStreamUrl(sid, turnIndex);
  return (
    <div className="border-line bg-raised mt-2 overflow-hidden rounded-lg border">
      {/* 视频 src 无法携带自定义头，直链 URL 不再需要认证参数 */}
      <video controls preload="metadata" className="max-h-80 w-full bg-black" src={src}>
        <track kind="captions" />
      </video>
      <div className="flex items-center justify-end px-2 py-1.5">
        <DownloadButton sid={sid} turnIndex={turnIndex} />
      </div>
    </div>
  );
}
