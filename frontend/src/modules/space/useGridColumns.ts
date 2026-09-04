// 个人空间自适应网格列数 hook（从 SpacePage 拆出，SavedTab 分组网格复用）。
// 单独成文件：SpacePage 与 SavedTab 互相引用，留在任一侧都会形成循环导入；
// 同时满足 react-refresh（组件文件不混出非组件导出）。
import { useCallback, useEffect, useRef, useState, type CSSProperties } from 'react';

/**
 * 自适应网格列数：callback ref 在网格元素挂载时（无论数据何时加载完）即测量一次，
 * 再用 ResizeObserver 跟随容器宽度变化重排，结果写 inline style 覆盖 CSS auto-fill。
 * 相比 useLayoutEffect + 固定 ref：网格元素晚于 effect 挂载时（loading 先行），
 * 后者会因 deps 不变而永不重跑、列数永远停在初始 1，导致全部单列。
 */
export function useGridColumns<T extends HTMLElement>(
  minCardWidth: number,
  gap: number,
  maxColumns = Infinity,
) {
  const [cols, setCols] = useState(1);
  const roRef = useRef<ResizeObserver | null>(null);

  const gridRef = useCallback(
    (el: T | null) => {
      // 元素卸载或 ref 重绑时，先断开旧的观察器
      roRef.current?.disconnect();
      roRef.current = null;
      if (!el) return;
      const update = () => {
        const width = el.clientWidth;
        const n = Math.min(
          maxColumns,
          Math.max(1, Math.floor((width + gap) / (minCardWidth + gap))),
        );
        setCols((prev) => (prev === n ? prev : n));
      };
      update();
      const ro = new ResizeObserver(update);
      ro.observe(el);
      roRef.current = ro;
    },
    [minCardWidth, gap, maxColumns],
  );

  // 组件卸载时断开观察，避免泄漏
  useEffect(
    () => () => {
      roRef.current?.disconnect();
      roRef.current = null;
    },
    [],
  );

  return {
    ref: gridRef,
    gridStyle: { gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` } as CSSProperties,
  };
}
