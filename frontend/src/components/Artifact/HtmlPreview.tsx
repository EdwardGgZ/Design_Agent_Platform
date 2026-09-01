// html 产物预览（原型页面设计域专用）：顶层「预览 / 源码」两个独立视图，
// 预览视图内再做三端设备切换（网页 1440 / 平板 768 / 手机 375）。
// 预览画布按设备基准宽度渲染 iframe，读取其文档真实高度后整体等比缩放到容器
// 宽度 —— 视觉结果与在浏览器同宽度窗口下打开一致（等价于浏览器 zoom out，非
// 响应式重排），卡片宽高比即网页宽高比，不会被拉长或留白；
// 源码视图独立撑满内容区，不参与设备宽度约束。
// 右栏产物面板 / 空间弹窗嵌入传 compact（隐藏下载按钮，高度随内容伸缩）。

import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Code2, Eye, Monitor, Smartphone, Tablet } from 'lucide-react';
import { artifactSourceUrl, artifactStreamUrl } from '../../api/sessions';
import { DownloadButton } from './DownloadButton';

/**
 * 三端设备基准视口（px）：网页以桌面 1440×900 为基准。
 * 高度同样固定 —— 视口即「浏览器窗口」，页面超出部分在 iframe 内滚动，
 * 与真实浏览器一致。不可改用内容实测高度：页面里的 100vh / min-height:100vh
 * 会与 iframe 高度形成正反馈（越高→内容越高→越高），画布会被无限拉长。
 */
const DEVICES = [
  { key: 'web', label: '网页', width: 1440, height: 900, Icon: Monitor },
  { key: 'tablet', label: '平板', width: 768, height: 1024, Icon: Tablet },
  { key: 'phone', label: '手机', width: 375, height: 812, Icon: Smartphone },
] as const;

/** 顶层视图：预览（含三端切换）与源码各自独立成视图。 */
const VIEWS = [
  { key: 'preview', label: '预览', Icon: Eye },
  { key: 'source', label: '源码', Icon: Code2 },
] as const;

type DeviceKey = (typeof DEVICES)[number]['key'];
type ViewKey = (typeof VIEWS)[number]['key'];

/** 消息内嵌模式的源码视图高度（较原 320px 放大，便于多读几行）。 */
const INLINE_CANVAS_H = 560;
/** 嵌入模式的最小高度：源码视图撑满内容区需要确定高度，短网页预览也据此居中。 */
const COMPACT_MIN_H = 480;

/** 源码视图：独立撑满内容区，深色代码块呈现（不受三端宽度约束）。 */
function SourcePanel({ src, compact = false }: { src: string; compact?: boolean }) {
  const [code, setCode] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setCode(null);
    setError(null);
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
    <div
      className={`flex flex-col overflow-hidden${compact ? ' min-h-0 flex-1' : ''}`}
      style={compact ? undefined : { height: INLINE_CANVAS_H }}
    >
      <div className="border-line bg-surface flex items-center justify-between border-b px-3 py-1.5">
        <span className="text-muted text-xs">HTML 源码</span>
        {code !== null && (
          <span className="text-muted text-[11px] tabular-nums">{(code.length / 1024).toFixed(1)} KB</span>
        )}
      </div>
      {error ? (
        <div className="text-err px-3 py-2 text-xs">{error}</div>
      ) : (
        <pre className="html-source-code min-h-0 flex-1 overflow-auto px-3 py-2 font-mono text-[11.5px] leading-relaxed whitespace-pre-wrap">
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
  /** 右栏 / 弹窗嵌入模式：隐藏下载按钮（外层已提供）且画布撑满父容器。 */
  compact?: boolean;
}) {
  const src = artifactStreamUrl(sid, turnIndex);
  const [view, setView] = useState<ViewKey>('preview');
  const [device, setDevice] = useState<DeviceKey>('web');
  const stageRef = useRef<HTMLDivElement>(null);
  const [stageW, setStageW] = useState(0);

  const active = DEVICES.find((d) => d.key === device) ?? DEVICES[0];
  const { width: deviceWidth, height: deviceHeight } = active;

  // 画布宽度：面板宽度变化（展开/收起、窗口缩放）时重算缩放比
  useLayoutEffect(() => {
    if (view !== 'preview') return;
    const el = stageRef.current;
    if (!el) return;
    const measure = () => setStageW((prev) => (prev === el.clientWidth ? prev : el.clientWidth));
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [view]);

  // 只缩不放：容器窄于基准宽度时整体等比缩小（等同于浏览器 zoom out），
  // 容器宽于基准宽度时按 1:1 呈现，避免放大失真。
  const scale = stageW > 0 ? Math.min(1, stageW / deviceWidth) : 1;
  const ready = view === 'preview' && stageW > 0;
  // 画布尺寸 = 设备视口 × 缩放比：宽高同比例，卡片即浏览器窗口的等比缩小版
  const stageH = Math.round(deviceHeight * scale);

  return (
    <div
      className={`border-line bg-raised flex flex-col overflow-hidden rounded-lg border${
        compact ? ' m-auto w-full' : ' mt-2'
      }`}
      // 嵌入模式高度由内容决定（保证等比）；给出下限，使源码视图也能撑满内容区
      style={compact ? { minHeight: COMPACT_MIN_H } : undefined}
    >
      {/* 顶层：预览 / 源码 视图切换 */}
      <div className="border-line flex items-center gap-1 border-b px-2 py-1.5">
        <div className="flex items-center gap-0.5">
          {VIEWS.map(({ key, label, Icon }) => (
            <button
              key={key}
              type="button"
              title={label}
              onClick={() => setView(key)}
              className={`flex items-center gap-1 rounded px-2 py-1 text-xs ${
                view === key ? 'bg-accent/10 text-accent' : 'text-muted hover:text-fg'
              }`}
            >
              <Icon size={13} />
              {label}
            </button>
          ))}
        </div>
        <div className="ml-auto flex items-center gap-1">
          {!compact && <DownloadButton sid={sid} turnIndex={turnIndex} />}
        </div>
      </div>

      {view === 'source' ? (
        <SourcePanel src={artifactSourceUrl(sid, turnIndex)} compact={compact} />
      ) : (
        <>
          {/* 预览：三端设备切换 + 当前基准宽度与缩放比 */}
          <div className="border-line flex items-center gap-1 border-b px-2 py-1.5">
            <div className="flex items-center gap-0.5">
              {DEVICES.map(({ key, label, width, height, Icon }) => (
                <button
                  key={key}
                  type="button"
                  title={`${label}（${width}×${height}）`}
                  onClick={() => setDevice(key)}
                  className={`flex items-center gap-1 rounded px-2 py-1 text-xs ${
                    device === key ? 'bg-accent/10 text-accent' : 'text-muted hover:text-fg'
                  }`}
                >
                  <Icon size={13} />
                  {label}
                </button>
              ))}
            </div>
            <span className="text-muted ml-auto text-[11px] tabular-nums">
              {deviceWidth}×{deviceHeight} · {Math.round(scale * 100)}%
            </span>
          </div>

          {/* 预览画布：iframe 按设备基准宽度渲染后整体等比缩放 */}
          <div
            ref={stageRef}
            className="bg-base relative w-full overflow-hidden"
            style={{ height: stageH }}
          >
            {ready && (
              <div
                style={{ width: Math.round(deviceWidth * scale), marginInline: 'auto' }}
              >
                <div
                  className="border-line bg-surface overflow-hidden rounded-xl border shadow-lg"
                  style={{
                    width: deviceWidth,
                    height: deviceHeight,
                    transform: `scale(${scale})`,
                    transformOrigin: 'top left',
                  }}
                >
                  <iframe
                    title="产物预览"
                    src={src}
                    className="h-full w-full border-0"
                    sandbox="allow-scripts allow-same-origin allow-popups allow-forms"
                  />
                </div>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
