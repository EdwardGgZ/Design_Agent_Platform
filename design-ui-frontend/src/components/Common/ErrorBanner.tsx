// 全局错误横幅（task 7.10）：info/warning/error/fatal 分级；fatal 不可关闭。
// 样式迁移至 errorBanner.css：固定宽度、水平居中、悬浮于页面顶部（fixed）。

import { AlertTriangle, Info, OctagonAlert, X, XCircle } from 'lucide-react';
import { useUiStore } from '../../store/uiStore';
import type { BannerLevel } from '../../store/uiStore';
import './errorBanner.css';

const LEVEL_META: Record<
  BannerLevel,
  { className: string; Icon: typeof Info }
> = {
  info: { className: 'error-banner--info', Icon: Info },
  warning: { className: 'error-banner--warning', Icon: AlertTriangle },
  error: { className: 'error-banner--error', Icon: XCircle },
  fatal: { className: 'error-banner--fatal', Icon: OctagonAlert },
};

export function ErrorBanner() {
  const banner = useUiStore((s) => s.banner);
  const dismissBanner = useUiStore((s) => s.dismissBanner);
  if (!banner) return null;

  const { className, Icon } = LEVEL_META[banner.level];
  return (
    <div role="alert" className={`error-banner ${className}`}>
      <Icon size={16} className="shrink-0" />
      <span className="error-banner-text">{banner.text}</span>
      {banner.closable && (
        <button
          type="button"
          onClick={dismissBanner}
          aria-label="关闭提示"
          className="error-banner-close"
        >
          <X size={16} />
        </button>
      )}
    </div>
  );
}
