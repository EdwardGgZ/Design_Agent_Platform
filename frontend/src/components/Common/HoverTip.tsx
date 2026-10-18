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
//
// 为什么不只靠 onMouseLeave（收起必须有兜底）：宿主内包的常是表单控件，「上传
// 文档」按钮在轮次进行中会变为 disabled（ModuleWorkspacePage 按 turnActive 禁用），
// 而 disabled 控件的鼠标事件语义与常规元素不同、React 也会抑制 disabled 目标上的
// enter/leave；流式回复的持续重渲染替换 DOM 节点同样会丢失 leave。任一情况下
// onMouseLeave 都不再到达 → hide() 永不执行 → 提示卡永久滞留（移走、点击都不消失，
// 直到下一次大重渲染才被冲掉）。因此展开期间另加一路 document 捕获阶段的
// mousemove 兜底：以「指针是否还在宿主矩形内」为收起判据，不依赖事件配对。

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

  // 按宿主当前矩形计算卡片位置。坐标未变时返回原对象 —— 否则每次 mousemove
  // 都会生成新 state 对象，流式回复期间等于按帧重渲染整棵输入区子树。
  const place = useCallback(() => {
    const host = hostRef.current;
    if (!host || !host.isConnected) return;
    const rect = host.getBoundingClientRect();
    const maxLeft = Math.max(EDGE, window.innerWidth - CARD_MAX_WIDTH - EDGE);
    const left = Math.min(rect.left, maxLeft);
    const top = rect.top - GAP;
    setPos((prev) =>
      prev && Math.abs(prev.left - left) < 0.5 && Math.abs(prev.top - top) < 0.5
        ? prev
        : { left, top },
    );
  }, []);

  const show = useCallback(() => {
    window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(place, SHOW_DELAY);
  }, [place]);

  const hide = useCallback(() => {
    window.clearTimeout(timerRef.current);
    timerRef.current = undefined;
    setPos(null);
  }, []);

  // 组件卸载时清掉未触发的延时，避免在已卸载组件上 setState
  useEffect(() => () => window.clearTimeout(timerRef.current), []);

  const open = pos !== null;
  // 展开期间的跟随与兜底收起：
  // - mousemove（document 捕获阶段，宿主内任何元素上的移动都能收到）：指针已
  //   不在宿主内、或宿主已从文档摘除 → 收起；仍在宿主内 → 重算位置，跟得上流式
  //   回复引起的布局位移（附件卡出现、消息栏高度变化）。
  // - scroll / resize：与 SelectPopup 同样保持贴位（宿主自身不动，但视口变化会
  //   影响水平夹取结果）。
  useEffect(() => {
    if (!open) return;
    const onMouseMove = (e: MouseEvent) => {
      const host = hostRef.current;
      const target = e.target as Node | null;
      if (!host || !host.isConnected || (target && !host.contains(target))) {
        hide();
        return;
      }
      place();
    };
    document.addEventListener('mousemove', onMouseMove, true);
    // 指针直接移出窗口（没有落点元素可当 mousemove 目标）时同样收起
    document.addEventListener('mouseleave', hide);
    window.addEventListener('scroll', place, true);
    window.addEventListener('resize', place);
    return () => {
      document.removeEventListener('mousemove', onMouseMove, true);
      document.removeEventListener('mouseleave', hide);
      window.removeEventListener('scroll', place, true);
      window.removeEventListener('resize', place);
    };
  }, [open, hide, place]);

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
