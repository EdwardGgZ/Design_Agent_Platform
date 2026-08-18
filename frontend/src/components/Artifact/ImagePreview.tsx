// 图片产物预览（drawio 设计域，svg/png 图表产物）：居中展示 + 下载。

import { artifactStreamUrl } from '../../api/sessions';
import { DownloadButton } from './DownloadButton';

export function ImagePreview({ sid, turnIndex }: { sid: string; turnIndex: number }) {
  const src = artifactStreamUrl(sid, turnIndex);
  return (
    <div className="border-line bg-raised mt-2 overflow-hidden rounded-lg border">
      <img src={src} alt="产物预览" className="max-h-80 w-full bg-black object-contain" />
      <div className="flex items-center justify-end px-2 py-1.5">
        <DownloadButton sid={sid} turnIndex={turnIndex} />
      </div>
    </div>
  );
}
