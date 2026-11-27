// 进行中动图：径向墨迹循环视频。底色（#eef1f5）已烘进画面，
// 与 .task-motion 的底面同色，缩到 28px 也看不出方块边界。
const MOTION_SRC = `${import.meta.env.BASE_URL}task-motion/radial-brush.webm`;

export function TaskMotion() {
  return (
    <span className="task-motion" aria-hidden="true">
      <span className="task-motion-fallback" />
      <video
        className="task-motion-video"
        src={MOTION_SRC}
        autoPlay
        loop
        muted
        playsInline
        preload="auto"
        tabIndex={-1}
      />
    </span>
  );
}
