const ANIMATED_SRC = `${import.meta.env.BASE_URL}task-motion/blue-mascot.png`;
const STILL_SRC = `${import.meta.env.BASE_URL}task-motion/blue-mascot-still.png`;

export function TaskMascot({ className = '' }: { className?: string }) {
  return (
    <span className={`task-mascot${className ? ` ${className}` : ''}`} aria-hidden="true">
      <img
        src={ANIMATED_SRC}
        alt=""
        draggable={false}
        onError={(event) => {
          const image = event.currentTarget;
          if (image.dataset.fallback) return;
          image.dataset.fallback = 'true';
          image.src = STILL_SRC;
        }}
      />
    </span>
  );
}
