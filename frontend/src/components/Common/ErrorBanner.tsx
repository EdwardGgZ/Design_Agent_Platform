// 全局错误横幅（task 7.10）：info/warning/error/fatal 分级；fatal 不可关闭。
// 样式令牌化（change: add-frontend-theme-density-a11y）：改用 .da-banner* 类（见 components.css）。

import { AlertTriangle, Info, OctagonAlert, X, XCircle } from 'lucide-react';
import { useUiStore } from '../../store/uiStore';
import type { BannerLevel } from '../../store/uiStore';

const LEVEL_META: Record<BannerLevel, { className: string; Icon: typeof Info }> = {
  info: { className: 'da-banner--info', Icon: Info },
  warning: { className: 'da-banner--warning', Icon: AlertTriangle },
  error: { className: 'da-banner--error', Icon: XCircle },
  fatal: { className: 'da-banner--fatal', Icon: OctagonAlert },
};

export function ErrorBanner() {
  const banner = useUiStore((s) => s.banner);
  const dismissBanner = useUiStore((s) => s.dismissBanner);
  if (!banner) return null;

  const { className, Icon } = LEVEL_META[banner.level];
  return (
    <div role="alert" className={`da-banner ${className}`}>
      <Icon size={16} className="da-banner__icon" />
      <span className="da-banner__body">{banner.text}</span>
      {banner.closable && (
        <button type="button" onClick={dismissBanner} aria-label="关闭提示" className="da-banner__close">
          <X size={16} />
        </button>
      )}
    </div>
  );
}
