// 个人空间卡片缩略图：视频产物显示首帧画面。
// src 追加 #t=0.1 媒体片段，提示浏览器加载后定位到 0.1s —— 仅 preload=metadata
// 时多数浏览器不 seek 不渲染画面，加上片段才有首帧可显示。静音、不自动播放。
export function VideoThumb({ src }: { src: string }) {
  return (
    <video
      className="thumb-frame-video"
      src={`${src}#t=0.1`}
      preload="metadata"
      muted
      playsInline
      tabIndex={-1}
    />
  );
}
