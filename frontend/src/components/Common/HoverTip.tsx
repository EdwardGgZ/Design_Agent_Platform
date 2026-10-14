// 悬停说明卡（通用浮层原语）：把一段多行说明挂到任意触发元素上，鼠标悬停浮出。
//
// 为什么 Portal + fixed（而非模型下拉那种纯 CSS 绝对定位）：本原语的宿主通常
// 处在带 overflow:hidden 的卡片里 —— 「上传文档」按钮外有 .upload-wrap
// （限宽截断）、内有 .chat-input-dock .chat-input-box（圆角卡片裁剪），绝对定位
// 的提示会被祖先直接裁掉。渲染到 body 并 fixed 定位可彻底脱离该层叠上下文。
//
// 定位沿用 SelectPopup 的技巧：top 锚到宿主上沿 - GAP，再用 translateY(-100%)
// 让卡片底边停在宿主上方 GAP 处 —— 无需先测量卡片高度即可贴到上方。水平方向按
// 宿主左沿对齐，并以卡片最大宽度夹取，避免在窄视口/靠右元素上溢出屏幕。

import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import './hoverTip.css';

/** 卡片与宿主的间距（px）。 */
const GAP = 8;
/** 视口左右安全边距（px）。 */
const EDGE = 12;
/** 悬停多久后浮出（ms）：鼠标掠过按钮时不闪一下。 */
const SHOW_DELAY = 120;
/** 卡片最大宽度（px）：与 hoverTip.css 的 max-width 同步，用于夹取水平位置。 */
const CARD_MAX_WIDTH = 280;

export interface HoverTipProps {
  /** 说明文案，逐行展示（每行一个块，不做换行拼接）。 */
  lines: readonly string[];
  /** 浮层无障碍标签。 */
  ariaLabel?: string;
  /** 触发元素（按钮及其包裹容器）。 */
  children: ReactNode;
}

export function HoverTip({ lines, ariaLabel, children }: HoverTipProps) {
  const hostRef = useRef<HTMLSpanElement>(null);
  const timerRef = useRef<number | undefined>(undefined);
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);

  // 按宿主当前矩形计算卡片位置（宿主未挂载/不可见时不更新）
  const place = useCallback(() => {
    const rect = hostRef.current?.getBoundingClientRect();
    if (!rect) return;
    const maxLeft = Math.max(EDGE, window.innerWidth - CARD_MAX_WIDTH - EDGE);
    setPos({ left: Math.min(rect.left, maxLeft), top: rect.top - GAP });
  }, []);

  const show = () => {
    window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(place, SHOW_DELAY);
  };
  const hide = () => {
    window.clearTimeout(timerRef.current);
    setPos(null);
  };

  // 组件卸载时清掉未触发的延时，避免在已卸载组件上 setState
  useEffect(() => () => window.clearTimeout(timerRef.current), []);

  const open = pos !== null;
  // 展开期间跟随滚动 / 缩放重算位置（与 SelectPopup 一致），避免卡片留在原处
  useEffect(() => {
    if (!open) return;
    window.addEventListener('scroll', place, true);
    window.addEventListener('resize', place);
    return () => {
      window.removeEventListener('scroll', place, true);
      window.removeEventListener('resize', place);
    };
  }, [open, place]);

  return (
    <span ref={hostRef} className="hover-tip-host" onMouseEnter={show} onMouseLeave={hide}>
      {children}
      {pos &&
        createPortal(
          <div
            className="hover-tip-card"
            role="tooltip"
            aria-label={ariaLabel}
            data-hover-tip="true"
            style={{ left: pos.left, top: pos.top }}
          >
            {lines.map((line) => (
              <span key={line} className="hover-tip-line">
                {line}
              </span>
            ))}
          </div>,
          document.body,
        )}
    </span>
  );
}
