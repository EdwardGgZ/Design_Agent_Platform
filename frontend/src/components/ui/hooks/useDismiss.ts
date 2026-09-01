// 非模态浮层关闭逻辑：Esc（仅关闭栈顶）+ 点击外部关闭 + 卸载清理。
// 与 src/hooks/useFocusTrap 职责分离：后者用于 Modal（焦点锁定），
// 本 hook 用于 Select / Menu / Tooltip（焦点不锁，Tab 可继续走）。

import { useEffect } from 'react';

/** 已打开的浮层栈（模块级）：保证一次 Esc 只关闭最上层。 */
const stack: string[] = [];

/** 生成浮层唯一 id（同一次会话内递增）。 */
let seq = 0;
function nextId(): string {
  seq += 1;
  return `dismiss-${seq}`;
}

export interface DismissOptions {
  /** 浮层内容元素（用于判定"点击是否落在浮层内"）。 */
  contentRef: React.RefObject<HTMLElement | null>;
  /** 触发器元素（点击触发器不应视为"外部点击"）。 */
  triggerRef?: React.RefObject<HTMLElement | null>;
  /** 关闭回调。 */
  onClose: () => void;
}

/**
 * 挂载浮层的 Esc / 外部点击关闭逻辑，返回本次浮层 id（供 aria 关联）。
 * 浮层未打开时（active=false）不注册任何监听。
 */
export function useDismiss(
  active: boolean,
  { contentRef, triggerRef, onClose }: DismissOptions,
): void {
  useEffect(() => {
    if (!active) return;
    const id = nextId();
    stack.push(id);

    const isInside = (target: Node): boolean => {
      if (contentRef.current?.contains(target)) return true;
      if (triggerRef?.current?.contains(target)) return true;
      return false;
    };

    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as Node | null;
      if (!target) return;
      if (isInside(target)) return;
      // 点击 iframe 内部时 target 为 iframe 元素本身，视作外部点击
      onClose();
    };

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      if (stack[stack.length - 1] !== id) return; // 仅栈顶响应
      e.stopPropagation();
      onClose();
    };

    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('keydown', onKeyDown);
      const i = stack.indexOf(id);
      if (i >= 0) stack.splice(i, 1);
    };
  }, [active, contentRef, triggerRef, onClose]);
}
