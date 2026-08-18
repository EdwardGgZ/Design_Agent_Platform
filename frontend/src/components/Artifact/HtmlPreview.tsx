// html 产物预览（原型页面设计域专用）：三端设备宽度切换（网页/平板/手机）
// + 源码查看（mode=source）。消息内嵌与右栏产物面板共用：
// 右栏嵌入传 compact（隐藏下载按钮，面板头已提供；iframe 撑满父容器）。

import { useEffect, useState } from 'react';
import { Code2, Monitor, Smartphone, Tablet, X } from 'lucide-react';
import { artifactSourceUrl, artifactStreamUrl } from '../../api/sessions';
import { DownloadButton } from './DownloadButton';

/** 三端设备宽度（px）；web 为 100%。 */
const DEVICE_WIDTHS = {
  web: null,
  tablet: 768,
  phone: 375,
} as const;

type DeviceKey = keyof typeof DEVICE_WIDTHS;

function SourcePanel({ src, onClose, full = false }: { src: string; onClose: () => void; full?: boolean }) {
  const [code, setCode] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetch(src)
      .then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.text();
      })
      .then((t) => {
        if (!cancelled) setCode(t);
      })
      .catch((e) => {
        if (!cancelled) setError(String(e));
      });
    return () => {
      cancelled = true;
    };
  }, [src]);

  return (
    <div className={full ? 'flex h-full flex-col' : 'relative border-t border-line'}>
      <div className="flex items-center justify-between border-b border-line px-3 py-2">
        <span className="text-muted text-xs">HTML 源码</span>
        <button
          type="button"
          onClick={onClose}
          className="text-muted hover:text-foreground flex items-center gap-1 rounded px-1.5 py-0.5 text-xs"
        >
          <X size={12} /> 返回预览
        </button>
      </div>
      {error ? (
        <div className="text-err px-3 pb-3 text-xs">{error}</div>
      ) : (
        <pre
          className={`${
            full ? 'flex-1 overflow-auto' : 'max-h-64 overflow-auto'
          } html-source-code px-3 py-2 font-mono text-[11.5px] leading-relaxed whitespace-pre-wrap`}
        >
          {code ?? '加载中…'}
        </pre>
      )}
    </div>
  );
}

export function HtmlPreview({
  sid,
  turnIndex,
  compact = false,
}: {
  sid: string;
  turnIndex: number;
  /** 右栏嵌入模式：隐藏下载按钮（面板头已提供）且 iframe 撑满父容器。 */
  compact?: boolean;
}) {
  const src = artifactStreamUrl(sid, turnIndex);
  const [device, setDevice] = useState<DeviceKey>('web');
  const [showSource, setShowSource] = useState(false);

  // 非 web 设备按固定宽度渲染预览帧，web 全宽
  const frameWidth = device !== 'web' ? DEVICE_WIDTHS[device] : null;

  return (
    <div
      className={`border-line bg-raised overflow-hidden rounded-lg border${
        compact ? ' flex h-full w-full flex-col' : ' mt-2'
      }`}
    >
      <div className="border-line flex items-center gap-1 border-b px-2 py-1.5">
        <div className="flex items-center gap-0.5">
          {(
            [
              ['web', '网页', Monitor],
              ['tablet', '平板', Tablet],
              ['phone', '手机', Smartphone],
            ] as const
          ).map(([key, label, Icon]) => (
            <button
              key={key}
              type="button"
              title={label}
              onClick={() => setDevice(key)}
              className={`flex items-center gap-1 rounded px-2 py-1 text-xs ${
                device === key ? 'bg-accent/10 text-accent' : 'text-muted hover:text-foreground'
              }`}
            >
              <Icon size={13} />
              {label}
            </button>
          ))}
        </div>
        <div className="ml-auto flex items-center gap-1">
          <button
            type="button"
            title="查看源码 / 返回预览"
            onClick={() => setShowSource((v) => !v)}
            className={`flex items-center gap-1 rounded px-2 py-1 text-xs ${
              showSource ? 'bg-accent/10 text-accent' : 'text-muted hover:text-foreground'
            }`}
          >
            <Code2 size={13} />
            {showSource ? '预览' : '源码'}
          </button>
          {!compact && <DownloadButton sid={sid} turnIndex={turnIndex} />}
        </div>
      </div>
      <div
        className={`transition-[max-width] duration-200${
          compact ? ' min-h-0 w-full flex-1' : ''
        }${frameWidth ? ' html-frame-narrow' : ''}`}
        style={{
          maxWidth: frameWidth ? `${frameWidth}px` : '100%',
          marginInline: 'auto',
          height: '100%',
        }}
      >
        {showSource ? (
          <div className="h-full overflow-auto">
            <SourcePanel src={artifactSourceUrl(sid, turnIndex)} onClose={() => setShowSource(false)} full />
          </div>
        ) : (
          <iframe
            title="产物预览"
            src={src}
            className={compact ? 'h-full w-full border-0' : 'h-80 w-full border-0'}
            sandbox="allow-scripts allow-same-origin allow-popups allow-forms"
          />
        )}
      </div>
    </div>
  );
}
