// 浮层定位：基于触发器 rect 计算位置，视口空间不足时自动翻转；
// 监听 scroll（capture）/ resize 重新定位，触发器滚出视口时回调关闭。

import { useCallback, useEffect, useLayoutEffect, useState } from 'react';

export type Placement = 'top' | 'bottom' | 'left' | 'right';

export interface PopoverPosition {
  top: number;
  left: number;
  /** 实际生效方向（可能发生翻转）。 */
  placement: Placement;
}

export interface UsePopoverPositionOptions {
  triggerRef: React.RefObject<HTMLElement | null>;
  contentRef: React.RefObject<HTMLElement | null>;
  placement?: Placement;
  /** 与触发器的间距。 */
  offset?: number;
  /** 触发器滚出视口时调用（由调用方决定是否关闭）。 */
  onOutOfView?: () => void;
}

/** 计算浮层在视口坐标系（position: fixed）下的位置。 */
export function usePopoverPosition(
  active: boolean,
  {
    triggerRef,
    contentRef,
    placement = 'bottom',
    offset = 6,
    onOutOfView,
  }: UsePopoverPositionOptions,
): PopoverPosition | null {
  const [pos, setPos] = useState<PopoverPosition | null>(null);

  const update = useCallback(() => {
    const trigger = triggerRef.current;
    const content = contentRef.current;
    if (!trigger || !content) return;
    const t = trigger.getBoundingClientRect();
    // 触发器不在视口内（滚动隐藏）→ 交由调用方处理
    if (t.bottom < 0 || t.top > window.innerHeight) {
      onOutOfView?.();
      return;
    }
    const c = content.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;

    let resolved: Placement = placement;
    const fits = (p: Placement): boolean => {
      if (p === 'bottom') return t.bottom + offset + c.height <= vh;
      if (p === 'top') return t.top - offset - c.height >= 0;
      if (p === 'right') return t.right + offset + c.width <= vw;
      return t.left - offset - c.width >= 0;
    };
    if (!fits(resolved)) {
      const opposite: Record<Placement, Placement> = {
        top: 'bottom',
        bottom: 'top',
        left: 'right',
        right: 'left',
      };
      if (fits(opposite[resolved])) resolved = opposite[resolved];
    }

    let top = 0;
    let left = 0;
    if (resolved === 'bottom' || resolved === 'top') {
      top = resolved === 'bottom' ? t.bottom + offset : t.top - offset - c.height;
      left = Math.min(Math.max(8, t.left), Math.max(8, vw - c.width - 8));
    } else {
      left = resolved === 'right' ? t.right + offset : t.left - offset - c.width;
      top = Math.min(Math.max(8, t.top), Math.max(8, vh - c.height - 8));
    }
    setPos((prev) =>
      prev && prev.top === top && prev.left === left && prev.placement === resolved
        ? prev
        : { top, left, placement: resolved },
    );
  }, [triggerRef, contentRef, placement, offset, onOutOfView]);

  // 内容尺寸需要在挂载后测量，故用 useLayoutEffect 先定位一帧
  useLayoutEffect(() => {
    if (!active) {
      setPos(null);
      return;
    }
    update();
  }, [active, update]);

  useEffect(() => {
    if (!active) return;
    const onScrollOrResize = () => update();
    window.addEventListener('scroll', onScrollOrResize, true);
    window.addEventListener('resize', onScrollOrResize);
    return () => {
      window.removeEventListener('scroll', onScrollOrResize, true);
      window.removeEventListener('resize', onScrollOrResize);
    };
  }, [active, update]);

  return pos;
}
