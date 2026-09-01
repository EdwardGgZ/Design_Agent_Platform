// 瞬时 toast 渲染层：连接重连中 / 已恢复 / 后端错误等信号。
// 与常驻横幅（Banner）区分：toast 自动消失或显式关闭，不阻塞主流程。
// 样式令牌化（change: add-frontend-theme-density-a11y）：不再硬编码 Tailwind 颜色，
// 改用 .da-toast* 类（见 components.css），暗色/亮色自动适配。

import { useEffect } from 'react';
import { useUiStore, type Toast, type ToastLevel } from '../../store/uiStore';

const LEVEL_CLASS: Record<ToastLevel, string> = {
  info: 'da-toast--info',
  success: 'da-toast--success',
  error: 'da-toast--error',
  warning: 'da-toast--warning',
};

function Spinner() {
  return (
    <svg
      className="da-spinner"
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
    >
      <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
      <path
        className="opacity-75"
        fill="currentColor"
        d="M4 12a8 8 0 018-8v4a4 4 0 00-4 4H4z"
      />
    </svg>
  );
}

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
      className={`da-toast ${LEVEL_CLASS[toast.level]}`}
    >
      <span className="da-toast__bar" aria-hidden="true" />
      {toast.spinner && <Spinner />}
      <div className="da-toast__body">
        <div className="da-toast__title">{toast.message}</div>
        {toast.detail && <div className="da-toast__detail">{toast.detail}</div>}
      </div>
      <button
        type="button"
        onClick={onClose}
        aria-label="关闭通知"
        className="da-toast__close"
      >
        ✕
      </button>
    </div>
  );
}

export function Toaster() {
  const toasts = useUiStore((s) => s.toasts);
  const dismiss = useUiStore((s) => s.dismissToast);

  return (
    <div data-testid="toaster" className="da-toaster">
      {toasts.map((t) => (
        <ToastItem key={t.id} toast={t} onClose={() => dismiss(t.id)} />
      ))}
    </div>
  );
}
