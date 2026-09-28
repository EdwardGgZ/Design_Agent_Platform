// 瞬时 toast 渲染层：连接重连中 / 已恢复 / 后端错误等信号。
// 与常驻横幅（Banner）区分：toast 自动消失或显式关闭，不阻塞主流程。
// 视觉按 reconnect-toast.html 原型：固定顶部正中央白卡片、橙色指示器、滑入动画。

import { useEffect } from 'react';
import { useUiStore, type Toast } from '../../store/uiStore';
import './toaster.css';

function ToastItem({ toast, onClose }: { toast: Toast; onClose: () => void }) {
  useEffect(() => {
    if (toast.sticky) return;
    const t = setTimeout(onClose, toast.duration);
    return () => clearTimeout(t);
  }, [toast.sticky, toast.duration, onClose]);

  const ariaLive = toast.level === 'error' ? 'assertive' : 'polite';

  return (
    <div
      data-testid="toast"
      data-toast-id={toast.id}
      data-toast-level={toast.level}
      role="status"
      aria-live={ariaLive}
      aria-atomic="true"
      className={`toast toast--${toast.level}`}
    >
      {toast.spinner ? (
        <span className="toast-spinner" aria-hidden="true" />
      ) : (
        <span className="toast-dot" aria-hidden="true" />
      )}
      <div className="toast-body">
        <div className="toast-title">{toast.message}</div>
        {toast.detail && <div className="toast-desc">{toast.detail}</div>}
      </div>
      {toast.closable && (
        <button type="button" onClick={onClose} aria-label="关闭通知" className="toast-close">
          ×
        </button>
      )}
    </div>
  );
}

export function Toaster() {
  const toasts = useUiStore((s) => s.toasts);
  const dismiss = useUiStore((s) => s.dismissToast);

  return (
    <div data-testid="toaster" className="toast-layer">
      {toasts.map((t) => (
        <ToastItem key={t.id} toast={t} onClose={() => dismiss(t.id)} />
      ))}
    </div>
  );
}
