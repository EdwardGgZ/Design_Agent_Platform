// 紧凑下拉浮层（模型 / 执行策略共用）。
//
// 为什么 Portal + fixed：浮层若作为触发按钮的子元素渲染，会被外层
// .chat-input-box 的不透明背景（var(--bg-input)）与圆角遮盖（菜单被截断/
// 半隐藏）。渲染到 body 并 fixed 定位可彻底脱离该层叠上下文。
//
// 样式：使用独立类 .select-popup（demo.css 中与 .model-dropdown 同款视觉），
// 不依赖「.select-trigger .model-dropdown」后代选择器 —— Portal 到 body 后
// 该选择器无法命中。菜单项沿用 .model-option 系列类，与原来渲染时完全一致。

import { useLayoutEffect, useState, type ReactNode, type RefObject } from 'react';
import { createPortal } from 'react-dom';

/** 浮层与触发按钮的间距（px）。 */
const GAP = 8;
/** 浮层最小宽度（px）。 */
const MIN_WIDTH = 200;

export interface SelectPopupProps {
  /** 是否展开。 */
  open: boolean;
  /** 浮层无障碍标签。 */
  ariaLabel: string;
  /** 触发按钮 ref —— 浮层固定定位的锚点。 */
  anchorRef: RefObject<HTMLElement | null>;
  /** 菜单项内容（若干 role="option" 元素）。 */
  children: ReactNode;
}

export function SelectPopup({ open, ariaLabel, anchorRef, children }: SelectPopupProps) {
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);

  // 展开时测量锚点位置；滚动 / 缩放时同步，避免浮层留在原处
  useLayoutEffect(() => {
    if (!open) {
      setPos(null);
      return;
    }
    const update = () => {
      const rect = anchorRef.current?.getBoundingClientRect();
      if (!rect) return;
      setPos({ left: rect.left, top: rect.top - GAP });
    };
    update();
    window.addEventListener('scroll', update, true);
    window.addEventListener('resize', update);
    return () => {
      window.removeEventListener('scroll', update, true);
      window.removeEventListener('resize', update);
    };
  }, [open, anchorRef]);

  if (!open || !pos) return null;

  return createPortal(
    <div
      className="select-popup"
      role="listbox"
      aria-label={ariaLabel}
      // 供调用方的「点击外部关闭」判断跳过自身：浮层渲染在 body（Portal），
      // 若用 rootRef.contains 判断，点击浮层内的选项会被误判为「外部点击」
      // 而先关闭浮层，随后 click 事件因节点卸载而丢失，选项无法选中。
      data-select-popup="true"
      style={{
        position: 'fixed',
        left: pos.left,
        // 顶边锚到按钮 top - GAP；整体上移自身高度，使底边停在按钮上方 GAP 处
        top: pos.top,
        minWidth: MIN_WIDTH,
        transform: 'translateY(-100%)',
      }}
    >
      {children}
    </div>,
    document.body,
  );
}
