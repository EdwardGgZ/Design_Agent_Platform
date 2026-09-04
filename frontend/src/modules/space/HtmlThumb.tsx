// 个人空间卡片缩略图：html 产物用 iframe 实况渲染页面顶部区域。
// 以固定 1280×800 桌面视口加载产物页，按卡片宽度等比缩放铺满，
// 超出卡片高度（120/150px）的部分直接裁掉 —— 封面只需传达页面观感。
import { useEffect, useRef, useState } from 'react';

const FRAME_W = 1280;
const FRAME_H = 800;

export function HtmlThumb({ src }: { src: string }) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const [scale, setScale] = useState(0);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const measure = () => {
      const w = el.clientWidth;
      if (w > 0) setScale(w / FRAME_W);
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  return (
    <div ref={wrapRef} className="thumb-frame">
      {scale > 0 && (
        <iframe
          src={src}
          title=""
          loading="lazy"
          scrolling="no"
          tabIndex={-1}
          // 缩略图只看不交互：不给 allow-popups/allow-forms，指针事件也屏蔽
          sandbox="allow-scripts allow-same-origin"
          style={{
            width: FRAME_W,
            height: FRAME_H,
            border: 0,
            transform: `scale(${scale})`,
            transformOrigin: 'top left',
            pointerEvents: 'none',
            background: '#fff',
          }}
        />
      )}
    </div>
  );
}
