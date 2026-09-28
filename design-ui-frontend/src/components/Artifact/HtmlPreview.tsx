// html 产物预览（网页原型界面生成助手域专用）：顶层「预览 / 源码」两个独立视图，
// 预览视图内再做三端设备切换（网页 1440 / 平板 768 / 手机 375）。
// 预览画布按设备基准宽度渲染 iframe，**按宽度适配**（宽铺满可视区、两侧无
// 空白）—— 页面长度由 iframe 高度自适应内容真实高度（长自适应铺满、无内部
// 滚动条），超出面板可视高度时由画布区纵向滚动查看；
// 源码视图独立撑满内容区，不参与设备宽度约束。
// 右栏产物面板 / 空间弹窗嵌入传 compact（隐藏下载按钮，高度随内容伸缩）。
//
// v2 布局（参照 产物预览界面原型v2.html）：单行工具栏（视图分段 + 设备分段 +
// 分辨率 + 缩放控件）、画布区（浏览器仿制栏 + iframe，顶部对齐）、底部状态栏。
// 缩放可手动调（±0.1，0.2~2.0），切换设备或首次测量到可视区时自动适配。

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { Minus, Plus } from 'lucide-react';

/**
 * 三端设备基准视口（px）：网页以桌面 1440×900 为基准。
 * 高度同样固定 —— 视口即「浏览器窗口」，页面超出部分在 iframe 内滚动，
 * 与真实浏览器一致。不可改用内容实测高度：页面里的 100vh / min-height:100vh
 * 会与 iframe 高度形成正反馈（越高→内容越高→越高），画布会被无限拉长。
 */
const DEVICES = [
  { key: 'web', label: '网页', width: 1440, height: 900, iconSize: 13 },
  { key: 'tablet', label: '平板', width: 768, height: 1024, iconSize: 15 },
  { key: 'phone', label: '手机', width: 375, height: 812, iconSize: 13 },
] as const;

/** 顶层视图：预览（含三端切换）与源码各自独立成视图。
 *  纯文字、无图标 —— 对齐 v2 原型 .seg（其 HTML 按钮内只有文字）。 */
const VIEWS = [
  { key: 'preview', label: '预览' },
  { key: 'source', label: '源码' },
] as const;

type DeviceKey = (typeof DEVICES)[number]['key'];
type ViewKey = (typeof VIEWS)[number]['key'];

/**
 * v2 原型（产物预览界面原型v2.html）的精确色值，集中定义便于整体维护。
 *
 * 工具栏按需求像素级对齐原型，故不走 --app-* 令牌 —— 预览区是独立悬浮窗口，
 * 原型为其定义了一套自成体系的表面色。代价：换主题时该区保持原型观感，不随
 * 主题联动。若日后要回到令牌方案，只改此对象即可，无需翻找各处样式。
 */
const PROTO_COLOR = {
  /** .seg / .device 槽底 —— 未激活按钮为 transparent，视觉上透出此色 */
  track: '#e9ebef',
  /** --surface：激活按钮白底、胶囊白底 */
  surface: '#ffffff',
  /** --border：胶囊与缩放按钮边框 */
  border: '#e7e8ec',
  /** --border-strong：分隔线 */
  borderStrong: '#d6d8dd',
  /** --text-1：激活按钮文字、强调数字 */
  text1: '#1c1f26',
  /** --text-2：未激活按钮文字、胶囊次级文字 */
  text2: '#5f6472',
  /** --text-3：「设备」「缩放」label */
  text3: '#9aa0ad',
} as const;

/**
 * 设备图标：直接沿用 v2 原型的 SVG 路径。
 * lucide 的 Tablet / Smartphone 形状与原型不同（平板缺底部横线与 home 圆点、
 * 手机为 width=14 x=5 而非 width=10 x=7），故不使用图标库，按原型逐路径还原。
 */
function DeviceIcon({
  device,
  size,
  className,
}: {
  device: DeviceKey;
  size: number;
  className?: string;
}) {
  const svg = {
    className,
    width: size,
    height: size,
    viewBox: '0 0 24 24',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 2,
    strokeLinecap: 'round' as const,
    strokeLinejoin: 'round' as const,
  };
  if (device === 'web') {
    return (
      <svg {...svg}>
        <rect x="2" y="3" width="20" height="14" rx="2" />
        <line x1="8" y1="21" x2="16" y2="21" />
        <line x1="12" y1="17" x2="12" y2="21" />
      </svg>
    );
  }
  if (device === 'tablet') {
    return (
      <svg {...svg}>
        <rect x="3.5" y="2.5" width="17" height="19" rx="2" />
        <line x1="9.5" y1="20.5" x2="14.5" y2="20.5" />
        <circle cx="12" cy="19" r="1.3" fill="currentColor" stroke="none" />
      </svg>
    );
  }
  return (
    <svg {...svg}>
      <rect x="7" y="2" width="10" height="20" rx="2" />
      <circle cx="12" cy="19" r="1" />
    </svg>
  );
}

/** 浏览器仿制栏高度（px）：三个窗口圆点 + 地址条，随画布整体缩放。 */
const MINI_BAR_H = 32;
/** 画布区内边距（px）：缩放适配时按可用空间扣除此值。 */
const STAGE_PAD = 18;
/** 缩放步进与边界。MAX 取 4：手机档 375 宽在常规面板上"宽铺满"需要 >2 的
 *  缩放（如 780/375≈2.08），上限 2 会把自动适配卡住、两侧留白。 */
const ZOOM_STEP = 0.1;
const ZOOM_MIN = 0.2;
const ZOOM_MAX = 4;

/** 消息内嵌模式的源码视图高度（较原 320px 放大，便于多读几行）。 */
const INLINE_CANVAS_H = 560;
/** 嵌入模式的最小高度：源码视图撑满内容区需要确定高度，短网页预览也据此居中。 */
const COMPACT_MIN_H = 480;

const clampZoom = (v: number) => Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, v));

/**
 * 按可视区**宽度**适配（宽铺满）：缩放比取 availW/w，两侧不留空白；
 * 页面长度由 iframe 高度自适应内容真实高度（见 contentH），超出可视区时
 * 由画布区纵向滚动查看。
 */
function fitWidthZoom(availW: number, w: number): number {
  if (availW <= 0 || w <= 0) return 1;
  return clampZoom(availW / w);
}

/**
 * 源码视图配色 —— 对齐 v2 原型 #codeView / .ln：
 *   容器 #0f172a 底 + #cbd5e1 字，13px / 行高 1.75 / padding 20px 24px
 *   .ln  行号 #475569（不可选中）
 * 不做语法着色：统一用前景色，仅行号以弱化色区分。
 */
const CODE_COLOR = {
  bg: '#0f172a',
  fg: '#cbd5e1',
  line: '#475569',
} as const;

/**
 * 源码视图：无标题栏（对齐 v2 原型 #codeView —— 直接是深色代码区，上方没有
 * 任何标题行），逐行渲染行号，不做语法着色，独立撑满内容区。
 */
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

  const lines = useMemo(() => (code === null ? null : code.split('\n')), [code]);

  return (
    <div
      className={`flex flex-col overflow-hidden${compact ? ' min-h-0 flex-1' : ''}`}
      style={compact ? undefined : { height: INLINE_CANVAS_H }}
    >
      {error ? (
        <div className="text-err px-3 py-2 text-xs">{error}</div>
      ) : (
        <div
          className="min-h-0 flex-1 overflow-auto font-mono"
          style={{
            background: CODE_COLOR.bg,
            color: CODE_COLOR.fg,
            fontSize: 13,
            lineHeight: 1.75,
            padding: '20px 24px',
          }}
        >
          {lines === null
            ? '加载中…'
            : lines.map((text, i) => (
                <div key={i}>
                  {/* 行号：弱化色 + 不可选中，避免复制代码时把行号一起带走。
                      代码正文统一用前景色，不做语法着色。 */}
                  <span
                    className="select-none"
                    style={{ color: CODE_COLOR.line, paddingRight: 14 }}
                  >
                    {i + 1}
                  </span>
                  {text}
                </div>
              ))}
        </div>
      )}
    </div>
  );
}

/**
 * 分段控件：灰底槽 + 白色激活滑块。
 * 逐项对齐 v2 原型 .seg / .device：
 *   槽    —— background #e9ebef、radius 10px、padding 3px、gap 0（按钮紧邻）
 *   按钮  —— 无边框、radius 8px、transition all .15s、white-space nowrap
 *   激活  —— 白底 + text-1 + font-weight 600 + shadow 0 1px 3px rgba(16,24,40,.08)
 * 两组仅内边距与字号不同（视图组 5/13px·13px，设备组 5/9px·12px），由
 * itemPadding / itemFontSize 区分；图标尺寸由各条目自带（平板 15，其余 13）。
 * 注：以上为原型值等比缩小约 15% 后的结果 —— 产物面板由 58% 收窄至 50%，
 * 原尺寸（7/18·14、7/12·13、图标 17·15）在中等窗口下挤不下。 */
function Segmented<K extends string>({
  items,
  activeKey,
  onSelect,
  itemPadding,
  itemFontSize,
}: {
  items: readonly {
    key: K;
    label: string;
    Icon?: (p: { size: number; className?: string }) => ReactNode;
    iconSize?: number;
  }[];
  activeKey: K;
  onSelect: (key: K) => void;
  /** 按钮内边距（v2 原型：视图组 7px 18px，设备组 7px 12px）。 */
  itemPadding: string;
  /** 按钮字号 px（v2 原型：视图组 14，设备组 13）。 */
  itemFontSize: number;
}) {
  return (
    <div
      className="flex flex-none items-center rounded-[9px] p-[2px]"
      // 槽底取原型 --chip-bg #e9ebef（偏蓝的中性灰）。此前用令牌 10% 混合得
      // #e9e9eb，B 通道差 4，与原型并排可见轻微色偏。
      // 槽圆角/内边距由原型 10/3 收敛为 9/2（配合工具栏整体缩小）。
      style={{ background: PROTO_COLOR.track }}
    >
      {items.map(({ key, label, Icon, iconSize = 13 }) => {
        const isActive = activeKey === key;
        return (
          <button
            key={key}
            type="button"
            onClick={() => onSelect(key)}
            className="flex flex-none items-center rounded-lg border-none whitespace-nowrap transition-all duration-150"
            style={{
              padding: itemPadding,
              fontSize: itemFontSize,
              gap: Icon ? 4 : undefined,
              // 未激活：transparent，透出槽色 #e9ebef（原型 .seg button）
              // 激活：白底 + text-1 + font-weight 600 + 原型阴影
              // 阴影精确取原型值；Tailwind 的 shadow-sm 与之不同（更小的模糊与透明度）
              background: isActive ? PROTO_COLOR.surface : 'transparent',
              color: isActive ? PROTO_COLOR.text1 : PROTO_COLOR.text2,
              fontWeight: isActive ? 600 : undefined,
              boxShadow: isActive ? '0 1px 3px rgba(16,24,40,0.08)' : 'none',
            }}
          >
            {/* flex-none：防止图标在窄容器里被挤压变形 */}
            {Icon && <Icon size={iconSize} className="flex-none" />}
            {label}
          </button>
        );
      })}
    </div>
  );
}

/** 浏览器仿制栏：窗口三色圆点 + 地址条（装饰性语义色，不随主题变化）。 */
function MiniBar({ label }: { label: string }) {
  return (
    <div
      className="border-line bg-raised flex flex-none items-center gap-2 border-b px-3"
      style={{ height: MINI_BAR_H }}
    >
      <span className="h-[10px] w-[10px] flex-none rounded-full" style={{ background: '#fb7185' }} />
      <span className="h-[10px] w-[10px] flex-none rounded-full" style={{ background: '#fbbf24' }} />
      <span className="h-[10px] w-[10px] flex-none rounded-full" style={{ background: '#34d399' }} />
      <div className="bg-base text-muted h-5 max-w-[340px] flex-1 overflow-hidden rounded-md px-2 text-[11px] leading-5 whitespace-nowrap">
        {label}
      </div>
    </div>
  );
}

export function HtmlPreview({
  streamUrl,
  sourceUrl,
  name,
  compact = false,
}: {
  /**
   * 预览流地址，由调用方按产物来源给出：会话产物走 artifactStreamUrl，
   * 收藏走 savedArtifactStreamUrl（收藏文件独立于会话产物存活，会话删除 /
   * 产物裁剪 / 会话桶 ILM 过期后仍可预览）。组件不感知产物存在哪，只负责渲染。
   */
  streamUrl: string;
  /** 源码视图地址，来源同 streamUrl。 */
  sourceUrl: string;
  /** 标题栏展示名（产物真实文件名，如 index.html）；不传则标题栏只留浏览器装饰。 */
  name?: string;
  /** 右栏 / 弹窗嵌入模式：画布撑满父容器（下载由外层提供）。 */
  compact?: boolean;
}) {
  const src = streamUrl;
  const [view, setView] = useState<ViewKey>('preview');
  const [device, setDevice] = useState<DeviceKey>('web');
  const [zoom, setZoom] = useState(1);
  const [loaded, setLoaded] = useState(false);
  // 画布可视区尺寸（已扣除内边距），用于自动适配缩放
  const viewportRef = useRef<HTMLDivElement>(null);
  const [avail, setAvail] = useState({ w: 0, h: 0 });
  // 用户是否手动调过缩放：调过后不再被自动适配覆盖，直到切换设备
  const userAdjustedRef = useRef(false);
  // iframe 内容自适应高度：页面真实内容高度（长自适应铺满，替代固定视口
  // 高度导致的 iframe 内部滚动）。onLoad 时读 contentDocument.scrollHeight
  // （产物与主站同源）；null 时回落设备基准高度。
  const frameRef = useRef<HTMLIFrameElement>(null);
  const [contentH, setContentH] = useState<number | null>(null);

  const active = DEVICES.find((d) => d.key === device) ?? DEVICES[0];
  const { width: deviceWidth, height: deviceHeight } = active;
  // 画布总高 = 仿制栏 + 页面内容高（自适应，未测得前回落设备基准高度）
  const frameW = deviceWidth;
  const frameH = MINI_BAR_H + (contentH ?? deviceHeight);

  // 测量画布可视区：面板展开/收起、窗口缩放时重算
  useLayoutEffect(() => {
    if (view !== 'preview') return;
    const el = viewportRef.current;
    if (!el) return;
    const measure = () => {
      const w = el.clientWidth - STAGE_PAD * 2;
      const h = el.clientHeight - STAGE_PAD * 2;
      setAvail((prev) => (prev.w === w && prev.h === h ? prev : { w, h }));
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [view]);

  // 自动适配：按可视区宽度铺满（两侧无空白）；用户手动调过则保持其选择
  useEffect(() => {
    if (view !== 'preview') return;
    if (userAdjustedRef.current) return;
    if (avail.w <= 0) return;
    setZoom(fitWidthZoom(avail.w, frameW));
  }, [view, avail.w, frameW]);

  // 读取 iframe 内容真实高度（长自适应）。产物与主站同源，可直接访问
  // contentDocument；上限保护：防止页面里 100vh/百分比布局与高度互相放大
  // （固定视口时代的正反馈警告），封顶为设备基准高度的 8 倍。
  const measureContent = useCallback(() => {
    const doc = frameRef.current?.contentDocument;
    if (!doc) return;
    const sh = Math.max(
      doc.documentElement?.scrollHeight ?? 0,
      doc.body?.scrollHeight ?? 0,
    );
    if (sh > 0) setContentH(Math.min(sh, deviceHeight * 8));
  }, [deviceHeight]);

  // 首帧渲染后（图片/字体加载完成）再测一次，修正首测偏差
  useEffect(() => {
    if (!loaded) return;
    const t = window.setTimeout(measureContent, 300);
    return () => window.clearTimeout(t);
  }, [loaded, measureContent]);

  const selectDevice = useCallback((key: DeviceKey) => {
    // 换设备即重新贴合（清除手动缩放标记）并重置内容高度（待新页面测量）
    userAdjustedRef.current = false;
    setDevice(key);
    setContentH(null);
    // iframe 带 key={device}，切换设备会重新挂载并重载页面：
    // 视口尺寸变了，需让页面按新视口重新布局与播放入场动画。若不重载，
    // 页面动画在首次加载时早已播完，切换后只剩静态终态（看起来「没有动画」）。
    // 重载期间状态栏显示「加载中…」。
    setLoaded(false);
  }, []);

  const zoomBy = useCallback((delta: number) => {
    userAdjustedRef.current = true;
    setZoom((z) => clampZoom(Number((z + delta).toFixed(2))));
  }, []);

  const ready = view === 'preview' && avail.w > 0;
  const zoomPct = Math.round(zoom * 100);
  // 占位尺寸 = 画布 × 缩放比，使滚动区域与视觉一致，不产生多余空白或遮挡
  const holderW = Math.round(frameW * zoom);
  const holderH = Math.round(frameH * zoom);
  // 为设备项挂上原型 SVG 图标（定义在 DEVICES 之外，避免静态数组里塞 JSX）
  const deviceItems = DEVICES.map((d) => ({
    ...d,
    Icon: (p: { size: number; className?: string }) => (
      <DeviceIcon device={d.key} size={p.size} className={p.className} />
    ),
  }));

  return (
    <div
      // 卡片根：对齐 v2 原型 .proto —— 白底（--app-surface）+ 16px 圆角 +
      // 原型阴影 0 10px 30px rgba(22,28,45,.10)，悬浮窗口观感。
      // 阴影取原型精确值：Tailwind 的 shadow-lg/xl 模糊与透明度都与之不同。
      className={`border-line bg-surface flex flex-col overflow-hidden border${
        // self-stretch：右栏 .video-preview-body 为 align-items:center 的 flex 容器，
        // 内容决定高度的卡片会被垂直居中，在画布上方留出大块空白；stretch 让卡片
        // 撑满内容区高度、画布紧贴工具栏。弹窗父容器为非 flex block，此属性不
        // 生效，行为不变（仍由 minHeight 下限 + 内容高度决定）。
        compact ? ' w-full self-stretch' : ' mt-2'
      }`}
      style={{
        borderRadius: 16,
        boxShadow: '0 10px 30px rgba(22,28,45,0.10)',
        // 嵌入模式高度由内容决定（保证等比）；给出下限，使源码视图也能撑满内容区
        ...(compact ? { minHeight: COMPACT_MIN_H } : null),
        // contain: paint — 对齐原型 .proto 的 overflow:hidden 语义。任何子
        // 元素（包括 iframe 卡片的圆角阴影、画布区溢出）都被裁剪在卡片根边
        // 界内，绝不会延伸到状态栏或卡片外。比依赖 flex 高度计算更可靠：
        // flex-1 在右栏 abs 定位容器里偶尔拿不到剩余高度，会让 iframe 直接
        // 撑开卡片根，把状态栏挤到底部仍画在卡片之外的几何位置。
        contain: 'paint',
      }}
    >
      {/* 单行工具栏：视图 | 设备 + 分辨率 | 缩放
          背景取 --app-surface-alt（原型 .toolbar 的 --surface-2 层），与下方画布
          形成「面板 / 次级面板 / 画布」三级层次；此前与卡片同色，融为一体。 */}
      <div
        data-html-preview-toolbar
        // v2 原型 .toolbar 为 height 58 / padding 0 18 / gap 12；但产物面板由
        // 58% 收窄为 50% 后该尺寸在中等窗口下会挤不下（控件被裁/触发横向滚动）。
        // 故整体等比缩小约 15%：height 50 / padding 0 12 / gap 8，各控件同比例收敛
        //（见下方 itemPadding、胶囊内边距与按钮尺寸），保持原型观感与可点面积。
        className="border-line bg-raised flex flex-none items-center border-b"
        // 空间不足时横向滚动而非裁剪：原型用 overflow:hidden，窄屏会直接裁掉
        // 最右侧的缩放控件（功能性损失），故保留 auto。滚动条改为可见的
        // 细条（此前 scrollbar-width:none + ::-webkit-scrollbar:hidden 会让人
        // 完全看不出可滚动，缩放被切掉时表现为「显示不全/被遮住」）。
        style={{
          overflowX: 'auto',
          height: 50,
          minHeight: 50,
          paddingLeft: 12,
          paddingRight: 12,
          gap: 6,
          scrollbarWidth: 'thin',
          scrollbarColor: 'rgba(100,116,139,.35) transparent',
        }}
      >
        {/* 细滚动条样式（内联 <style>，避免影响全局） */}
        <style>{`div[data-html-preview-toolbar]::-webkit-scrollbar{height:6px}div[data-html-preview-toolbar]::-webkit-scrollbar-thumb{background:rgba(100,116,139,.3);border-radius:3px}div[data-html-preview-toolbar]::-webkit-scrollbar-track{background:transparent}`}</style>
        {/* 视图组：原型 7px 18px / 14 → 5px 11px / 13（较旧 13px 再收窄，
            让整条工具栏在中宽面板下免横向滚动，缩放控件完整可见） */}
        <Segmented
          items={VIEWS}
          activeKey={view}
          onSelect={setView}
          itemPadding="5px 11px"
          itemFontSize={13}
        />
        {/* 分隔线：原型 .divider 1×26px → 1×20px（配合更矮的工具栏） */}
        <span
          aria-hidden
          className="h-[20px] w-px flex-none"
          style={{ background: PROTO_COLOR.borderStrong }}
        />
        {/* 「设备」弱化 label：原型 .lbl 12px → 11px */}
        <span className="flex-none text-[11px]" style={{ color: PROTO_COLOR.text3 }}>
          设备
        </span>
        {/* 设备组：原型 7px 12px / 13 / 图标 15·17 → 5px 8px / 12 / 图标 13·15 */}
        <Segmented
          items={deviceItems}
          activeKey={device}
          onSelect={selectDevice}
          itemPadding="5px 8px"
          itemFontSize={12}
        />
        {/* 「分辨率」胶囊：原型 padding 6/12、字号 13 → 3/8、字号 12 */}
        <div
          className="flex flex-none items-center whitespace-nowrap"
          style={{
            background: PROTO_COLOR.surface,
            border: `1px solid ${PROTO_COLOR.border}`,
            padding: '3px 8px',
            borderRadius: 8,
            fontSize: 12,
            gap: 4,
          }}
        >
          <span style={{ color: PROTO_COLOR.text2 }}>分辨率</span>
          <b className="font-semibold tabular-nums" style={{ color: PROTO_COLOR.text1 }}>
            {deviceWidth} × {deviceHeight}
          </b>
        </div>
        <span
          aria-hidden
          className="h-[20px] w-px flex-none"
          style={{ background: PROTO_COLOR.borderStrong }}
        />
        {/* 「缩放」弱化 label：同「设备」→ 11px */}
        <span className="flex-none text-[11px]" style={{ color: PROTO_COLOR.text3 }}>
          缩放
        </span>
        {/* 缩放胶囊：原型 .zoom 32×32 / 52px 百分比 / 图标 15 → 28×28 / 44px / 13 */}
        <div className="flex flex-none items-center" style={{ gap: 4 }}>
          <button
            type="button"
            onClick={() => zoomBy(-ZOOM_STEP)}
            disabled={zoom <= ZOOM_MIN}
            aria-label="缩小"
            title="缩小"
            className="hover:border-accent hover:text-accent flex flex-none items-center justify-center disabled:opacity-40"
            style={{
              width: 28,
              height: 28,
              background: PROTO_COLOR.surface,
              border: `1px solid ${PROTO_COLOR.border}`,
              borderRadius: 8,
              fontSize: 15,
              lineHeight: 1,
              color: PROTO_COLOR.text2,
            }}
          >
            <Minus size={13} />
          </button>
          <span
            className="text-center font-semibold tabular-nums"
            style={{ minWidth: 40, fontSize: 12, color: PROTO_COLOR.text1 }}
          >
            {zoomPct}%
          </span>
          <button
            type="button"
            onClick={() => zoomBy(ZOOM_STEP)}
            disabled={zoom >= ZOOM_MAX}
            aria-label="放大"
            title="放大"
            className="hover:border-accent hover:text-accent flex flex-none items-center justify-center disabled:opacity-40"
            style={{
              width: 28,
              height: 28,
              background: PROTO_COLOR.surface,
              border: `1px solid ${PROTO_COLOR.border}`,
              borderRadius: 8,
              fontSize: 15,
              lineHeight: 1,
              color: PROTO_COLOR.text2,
            }}
          >
            <Plus size={13} />
          </button>
        </div>
        <div className="ml-auto flex flex-none items-center gap-1" />
      </div>

      {view === 'source' ? (
        <SourcePanel src={sourceUrl} compact={compact} />
      ) : (
        <>
          {/* 画布区：顶部对齐 + 内部滚动，超高时在此滚动而非挤动外层布局 */}
          <div
            ref={viewportRef}
            className={`bg-base min-h-0 w-full overflow-auto${compact ? ' flex-1' : ''}`}
            style={{
              padding: STAGE_PAD,
              // 预留滚动条槽位：避免滚动条出现/消失导致可视宽度抖动、缩放反复重算
              scrollbarGutter: 'stable',
              ...(compact ? undefined : { height: INLINE_CANVAS_H }),
            }}
          >
            {ready && (
              // overflow:hidden 是此处的关键（此前遗漏）：
              // transform:scale() 只改变视觉尺寸，**不改变布局尺寸** —— 内层
              // frame 的布局盒子仍为 frameW×frameH（如 1440×932），远超 holder
              // 的 holderW×holderH（如 720×466）。没有 overflow 时，该布局盒子
              // 连同 shadow-lg 阴影（向下偏移 10px + 模糊 15px）会溢出 holder，
              // 沿画布区向下蔓延并压在状态栏上，表现为左下角/右下角被圆角阴影
              // 遮住。此前的 contain:paint 与 z-index 均无法解决，因为问题出在
              // 布局盒子溢出，而非层叠顺序或绘制裁剪。
              <div
                // 宽度超出可视区时禁用 auto 居中：溢出内容用 margin-inline:auto
                // 会让左侧落到滚动区之外、永远滚不到（表现为左半边被裁），
                // 故此时左对齐，由画布区横向滚动让用户手动滑动查看；
                // 宽度能放下时仍居中（平板/手机档）。
                style={{
                  width: holderW,
                  height: holderH,
                  overflow: 'hidden',
                  marginInline: holderW > avail.w ? 0 : 'auto',
                }}
              >
                <div
                  className="border-line bg-surface flex flex-col overflow-hidden rounded-xl border shadow-lg"
                  style={{
                    width: frameW,
                    height: frameH,
                    transform: `scale(${zoom})`,
                    transformOrigin: 'top left',
                    // 对齐 v2 原型 #frame：position+z-index=1
                    position: 'relative',
                    zIndex: 1,
                  }}
                >
                  <MiniBar label={name ?? ''} />
                  <iframe
                    // key 绑定设备：切换设备时重新挂载 iframe，页面重新加载，
                    // 使入场动画（CSS keyframes / JS 动效）在新视口下重头播放。
                    // 不重载的话页面仅在首次加载时播一次动画，切换后只剩终态。
                    key={device}
                    ref={frameRef}
                    title="产物预览"
                    src={src}
                    className="w-full flex-none border-0"
                    // 高度自适应页面内容真实高度（长铺满、无内部滚动条）；
                    // 未测得前回落设备基准高度
                    style={{ height: contentH ?? deviceHeight }}
                    onLoad={() => {
                      setLoaded(true);
                      measureContent();
                    }}
                    sandbox="allow-scripts allow-same-origin allow-popups allow-forms"
                  />
                </div>
              </div>
            )}
          </div>

          {/* 底部状态栏：渲染状态 / 缩放 / 设备与视口尺寸。
              完整对齐 v2 原型 .statusbar：height 30px / padding 0 18px /
              font-size 12px / gap 16px / color --text-3。
              padding 0 18px 尤为关键：卡片根圆角为 16px，若左右内边距小于
              16px（此前为 12px），状态栏两端内容会落进圆角裁剪区被切掉 ——
              这正是左下角绿点与右下角尺寸文字被裁的原因。原型取 18px > 16px，
              内容自然避开圆角。
              另加不透明背景与 z-index=2：确保画布内容意外溢出也不透出。 */}
          <div
            className="border-line flex flex-none items-center border-t"
            style={{
              height: 30,
              minHeight: 30,
              padding: '0 18px',
              gap: 16,
              fontSize: 12,
              color: PROTO_COLOR.text3,
              position: 'relative',
              zIndex: 2,
              background: PROTO_COLOR.surface,
            }}
          >
            <span className="flex items-center whitespace-nowrap">
              <span
                className="mr-1.5 inline-block h-[7px] w-[7px] rounded-full"
                style={{ background: loaded ? '#34d399' : 'var(--app-border)' }}
              />
              {loaded ? '渲染完成' : '加载中…'}
            </span>
            <span className="whitespace-nowrap tabular-nums">缩放 {zoomPct}%</span>
            <span className="flex-1" />
            <span className="whitespace-nowrap tabular-nums">
              {active.label} · {deviceWidth} × {deviceHeight}
            </span>
          </div>
        </>
      )}
    </div>
  );
}
