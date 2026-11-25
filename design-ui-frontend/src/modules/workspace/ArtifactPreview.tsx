// 通用产物预览面板（三技能共用）：video → MediaPlayer / image → 图片 / html → HtmlPreview。
// 默认收起（宽 0）、展开至 50%（min 360px），新产物轮到达由上层 ModuleWorkspacePage
// 自动展开；一个会话多轮产物时，轮次选择在标题栏以 TurnSelect 下拉呈现。

import { artifactSourceUrl, artifactStreamUrl, downloadArtifact, saveArtifact, unsaveArtifact } from '../../api/sessions';
import { extractErrorDetail } from '../../api/client';
import { useEffect, useRef, useState } from 'react';
import { HtmlPreview } from '../../components/Artifact/HtmlPreview';
import { VideoModuleIcon } from '../../shared/icons';
import { MediaPlayer } from './MediaPlayer';
import type { GenerationMode } from '../../types/session';

export interface ArtifactPreviewProps {
  open: boolean;
  onClose: () => void;
  sid: string | null;
  /** 当前会话携带产物的轮次索引（升序）。 */
  artifactTurns: number[];
  /** 轮次 → 产物真实文件名（仅预览标题展示用；缺省回退「第 N 轮产物」）。 */
  turnFilenames?: Record<number, string | undefined>;
  /** 预览面板正在播放的轮次；null 时展示占位。 */
  activeTurn: number | null;
  onSelectTurn: (turnIndex: number) => void;
  /** 产物媒体类型（由 AgentRegistry 派生，如 video/mp4 / text/html / image/svg+xml）。 */
  mediaType: string;
  /** 当前会话的原型生成模式；决定 HTML 产物预览视口。 */
  generationMode?: GenerationMode;
  /** 是否展示多轮产物切换（false → 仅展示当前/最新轮，如文生视频）。默认 true。 */
  showTurnSwitcher?: boolean;
  /** 当前会话已收藏产物的轮次索引（升序；来源后端轮次 saved_at，随历史回显/收藏同步）。 */
  savedTurns: number[];
  /** 收藏成功后的回调（通知上层同步 store，收藏按钮即刻点亮）。 */
  onSaveStateChange: (turnIndex: number, saved: boolean) => void;
}

/**
 * 轮次下拉选择器：标题栏中的「第 N 轮产物 ▾」按钮，点击展开轮次列表，
 * 点选后收起并切换预览。替代原先占一整行的轮次切换按钮条。
 *
 * 交互：点击按钮开合；展开时点击面板外部或按 Esc 关闭；选中某轮后立即收起。
 * 仅一轮时不渲染下拉箭头、点击不展开（无可选内容）。
 */
/**
 * 轮次下拉选择器 —— 样式逐像素对齐「第3轮产物下拉框美化.html」：
 * 白底胶囊按钮（轮次数字徽章 + 标签 + 箭头）+ 浮层下拉面板（14px 圆角、
 * 大阴影、0.18s 入场动画、选中项 accent 反色 + 对勾）。
 *
 * 文案沿用现有「第 N 轮产物」。原型中的以下元素未搬：
 *   - 按钮副标题（「1 分钟前 · 已生成」）与列表项副标题（「草稿 · 结构初稿」）
 *     —— 无真实时间/状态数据，不展示假信息；
 *   - 面板标题「选择产物版本」、底部「新建一轮产物」按钮
 *     —— 后者无对应功能（产物轮次由会话过程产生，无法手动新建）。
 *
 * 交互：点击按钮开合；展开时点击面板外部或按 Esc 关闭；选中某轮后立即收起。
 * 仅一轮时不渲染下拉箭头、点击不展开（无可选内容）。
 */
/** 下拉框原型（第3轮产物下拉框美化.html :root）的精确色值 */
const SELECT_COLOR = {
  surface: '#ffffff',
  surface2: '#f7f8fa',
  border: '#e7e8ec',
  borderStrong: '#d6d8dd',
  text1: '#1c1f26',
  text2: '#5f6472',
  text3: '#9aa0ad',
  accent: '#3d6ef7',
  accentSoft: '#eef2ff',
  /** 徽章描边（原型 .round 的 border 色） */
  accentBorder: '#d7e0ff',
} as const;

function TurnSelect({
  turns,
  activeTurn,
  filenames,
  onSelect,
}: {
  turns: number[];
  activeTurn: number;
  /** 轮次 → 产物真实文件名；有值时显示「文件名 · 第 N 轮」，缺省仅「第 N 轮」。 */
  filenames?: Record<number, string | undefined>;
  onSelect: (turnIndex: number) => void;
}) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const single = turns.length <= 1;
  const label = (turn: number) => {
    const f = filenames?.[turn];
    return f ? `${f} · 第 ${turn + 1} 轮` : `第 ${turn + 1} 轮`;
  };

  // 点击外部 / Esc 关闭
  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: PointerEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  return (
    <div ref={rootRef} style={{ position: 'relative', flex: '0 0 auto' }}>
      {/* 触发按钮：逐像素对齐原型 .select-btn —— 34px 高白底胶囊，
          轮次数字徽章（22×22 accent 浅底）+ 「第 N 轮产物」标签 + 箭头。
          悬停 title 显示产物文件名（label 里不重复，避免标题栏拥挤）。
          hover 变灰底深边框；展开时边框变 accent 并带 3px 浅蓝光环。 */}
      <button
        type="button"
        onClick={() => !single && setOpen((v) => !v)}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`当前第 ${activeTurn + 1} 轮产物${single ? '' : '，点击切换'}`}
        title={filenames?.[activeTurn] ?? `第 ${activeTurn + 1} 轮产物`}
        className="flex items-center rounded-[9px] border bg-white outline-none transition-all duration-[180ms] select-none hover:bg-[#f7f8fa] hover:border-[#d6d8dd]"
        style={{
          gap: 8,
          height: 34,
          padding: '0 6px 0 12px',
          // borderColor 必须显式给全：Tailwind v4 的 `border` 类默认色是
          // currentColor（v3 是灰色），不设的话边框会取文字色 #1c1f26，
          // 表现为鼠标未悬停/未展开时按钮带一圈"黑框"。
          borderColor: open ? SELECT_COLOR.accent : SELECT_COLOR.border,
          boxShadow: open ? `0 0 0 3px ${SELECT_COLOR.accentSoft}` : 'none',
          cursor: single ? 'default' : 'pointer',
        }}
      >
        {/* 轮次数字徽章（原型 .round：22×22 / 圆角 7 / accent-soft 底） */}
        <span
          className="flex flex-none items-center justify-center"
          style={{
            width: 22,
            height: 22,
            borderRadius: 7,
            background: SELECT_COLOR.accentSoft,
            border: `1px solid ${SELECT_COLOR.accentBorder}`,
            fontSize: 11,
            fontWeight: 700,
            color: SELECT_COLOR.accent,
          }}
        >
          {activeTurn + 1}
        </span>
        <span
          style={{ fontSize: 13, fontWeight: 600, color: SELECT_COLOR.text1, whiteSpace: 'nowrap' }}
        >
          第 {activeTurn + 1} 轮产物
        </span>
        {!single && (
          <span
            className="flex flex-none items-center justify-center"
            style={{
              width: 20,
              height: 20,
              marginLeft: 2,
              color: open ? SELECT_COLOR.accent : SELECT_COLOR.text3,
              transform: open ? 'rotate(180deg)' : 'none',
              transition: 'transform .2s, color .2s',
            }}
          >
            <svg
              width="14"
              height="14"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2.2"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <polyline points="6 9 12 15 18 9" />
            </svg>
          </span>
        )}
      </button>

      {open && !single && (
        <>
          {/* 入场动画（原型 .dropdown 的 opacity + translateY + scale 过渡）。
              keyframes 定义在组件内而非 demo.css/index.css，避免污染全局样式；
              名字带前缀防冲突。卸载时无过渡（直接消失），与原型的收起过渡有
              差异，但点选后立即收起的交互下感知很弱。 */}
          <style>{`@keyframes oh-turn-drop-in{from{opacity:0;transform:translateY(-6px) scale(.98)}to{opacity:1;transform:translateY(0) scale(1)}}`}</style>
          <div
            role="listbox"
            aria-label="选择产物轮次"
            style={{
              position: 'absolute',
              top: 'calc(100% + 8px)',
              left: 0,
              zIndex: 30,
              // 宽度随内容自适应（原型的 280px 是给带副标题的列表项定的；
              // 本实现列表项仅一行文字，280px 会显得空旷拖沓）
              width: 'max-content',
              maxWidth: 'calc(100vw - 48px)',
              background: SELECT_COLOR.surface,
              border: `1px solid ${SELECT_COLOR.border}`,
              borderRadius: 14,
              boxShadow: '0 18px 46px rgba(22,28,45,.16)',
              padding: 6,
              maxHeight: 300,
              overflowY: 'auto',
              animation: 'oh-turn-drop-in .18s ease',
              transformOrigin: 'top left',
            }}
          >
            {turns.map((turn) => {
              const isActive = turn === activeTurn;
              return (
                <button
                  key={turn}
                  type="button"
                  role="option"
                  aria-selected={isActive}
                  onClick={() => {
                    onSelect(turn);
                    // 选中后立即收起（与原型的「点即切」体验一致）
                    setOpen(false);
                  }}
                  className="flex w-full items-center text-left transition-colors duration-150 hover:bg-[#f7f8fa]"
                  style={{
                    gap: 10,
                    padding: '9px 10px',
                    borderRadius: 9,
                    border: 'none',
                    cursor: 'pointer',
                    whiteSpace: 'nowrap',
                    background: isActive ? SELECT_COLOR.accentSoft : 'transparent',
                  }}
                >
                  {/* 轮次徽章（原型 .item .round）：选中时反色为 accent 实底白字 */}
                  <span
                    className="flex flex-none items-center justify-center"
                    style={{
                      width: 26,
                      height: 26,
                      borderRadius: 8,
                      fontSize: 12,
                      fontWeight: 700,
                      background: isActive ? SELECT_COLOR.accent : SELECT_COLOR.surface2,
                      border: `1px solid ${isActive ? SELECT_COLOR.accent : SELECT_COLOR.border}`,
                      color: isActive ? '#fff' : SELECT_COLOR.text2,
                    }}
                  >
                    {turn + 1}
                  </span>
                  <span
                    style={{
                      flex: 1,
                      minWidth: 0,
                      fontSize: 13,
                      fontWeight: 600,
                      color: SELECT_COLOR.text1,
                    }}
                  >
                    {label(turn)}
                  </span>
                  {/* 对勾（原型 .check）：默认缩小隐藏，选中时放大浮现 */}
                  <svg
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2.5"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    className="flex-none"
                    style={{
                      width: 16,
                      height: 16,
                      color: SELECT_COLOR.accent,
                      opacity: isActive ? 1 : 0,
                      transform: isActive ? 'scale(1)' : 'scale(.5)',
                      transition: 'all .18s',
                    }}
                  >
                    <polyline points="20 6 9 17 4 12" />
                  </svg>
                </button>
              );
            })}
          </div>
        </>
      )}
    </div>
  );
}

function Placeholder({ label }: { label: string }) {
  return (
    <div className="video-placeholder">
      <div className="video-placeholder-icon">
        <VideoModuleIcon />
      </div>
      <div className="video-placeholder-title">暂无产物</div>
      <div className="video-placeholder-text">
        在左侧对话中描述你的需求，轮次完成且携带产物时会自动在此{label}
      </div>
    </div>
  );
}

/** 按媒体类型渲染产物内容（video 播放器 / image 图片 / html 三端预览 / 其余下载占位）。 */
function ArtifactView({
  sid,
  turnIndex,
  mediaType,
  generationMode,
  filename,
}: {
  sid: string;
  turnIndex: number;
  mediaType: string;
  generationMode?: GenerationMode;
  /** 产物真实文件名（仅预览标题展示用）；缺省回退「第 N 轮产物」。 */
  filename?: string | null;
}) {
  if (mediaType.startsWith('video/')) {
    // 下载统一由面板头部按钮触发（MediaPlayer 内嵌下载仅对视频有意义）
    return <MediaPlayer key={turnIndex} src={artifactStreamUrl(sid, turnIndex)} />;
  }
  if (mediaType.startsWith('image/')) {
    return (
      <div className="flex h-full w-full items-center justify-center overflow-auto bg-black/10 p-4">
        <img
          src={artifactStreamUrl(sid, turnIndex)}
          alt="产物预览"
          className="max-h-full max-w-full object-contain"
        />
      </div>
    );
  }
  if (mediaType.startsWith('text/html')) {
    // html 产物：三端设备切换 + 源码查看（与消息内嵌 HtmlPreview 同源，compact 撑满面板）
    return (
      <HtmlPreview
        key={`${turnIndex}:${generationMode ?? 'default'}`}
        streamUrl={artifactStreamUrl(sid, turnIndex)}
        sourceUrl={artifactSourceUrl(sid, turnIndex)}
        name={filename ? `${filename} · 第 ${turnIndex + 1} 轮` : `第 ${turnIndex + 1} 轮`}
        generationMode={generationMode}
        compact
      />
    );
  }
  return (
    <div className="video-placeholder">
      <div className="video-placeholder-title">该产物类型暂不支持内嵌预览</div>
      <div className="video-placeholder-text">请使用右上角「下载」按钮获取文件</div>
    </div>
  );
}

/** 按媒体类型取下载默认文件名（video 沿用 sid_turn 命名，其余用产物语义名）。 */
function downloadName(sid: string, turnIndex: number, mediaType: string): string {
  const ext =
    mediaType === 'text/html'
      ? 'html'
      : mediaType.startsWith('image/')
        ? mediaType.slice('image/'.length).replace('svg+xml', 'svg')
        : mediaType.startsWith('video/')
          ? mediaType.slice('video/'.length).replace('mp4', 'mp4')
          : 'bin';
  return `${sid.slice(0, 8)}_turn${turnIndex}.${ext}`;
}

export function ArtifactPreview({
  open,
  onClose,
  sid,
  artifactTurns,
  turnFilenames,
  activeTurn,
  onSelectTurn,
  mediaType,
  generationMode,
  showTurnSwitcher = true,
  savedTurns,
  onSaveStateChange,
}: ArtifactPreviewProps) {
  const playable = open && sid !== null && activeTurn !== null;
  const isVideo = mediaType.startsWith('video/');
  // 全屏预览：点击工具栏「全屏」按钮让预览面板铺满整个视口，再点还原。
  // 仅影响面板自身（position: fixed 脱离三栏布局），关闭面板时随组件卸载自动还原。
  const [fullscreen, setFullscreen] = useState(false);
  // html 产物：面板加宽（wide），让等比缩放后的网页预览卡片更大
  const isHtml = mediaType.startsWith('text/html');
  // 收藏态派生自会话 store 的 savedTurns（数据源为后端轮次 saved_at）：
  // 历史回显/重开/切轮次都正确点亮，不在本地缓存一份（曾导致重开丢失收藏态）。
  const saved = activeTurn !== null && savedTurns.includes(activeTurn);
  // 收藏/取消收藏切换：已收藏（saved=true）→ 调 unsaveArtifact 取消；
  // 未收藏 → saveArtifact 收藏（后端有每用户收藏上限，409 时提示先清理）。
  // 与个人空间 SavedTab 的取消收藏共用同一 API，状态经 onSaveStateChange
  // 同步回会话 store（savedTurns），按钮点亮/熄灭即时反馈。
  const handleSave = async () => {
    if (sid === null || activeTurn === null) return;
    try {
      if (saved) {
        await unsaveArtifact(sid, activeTurn);
        onSaveStateChange(activeTurn, false);
      } else {
        await saveArtifact(sid, activeTurn);
        onSaveStateChange(activeTurn, true);
      }
    } catch (err) {
      window.alert((await extractErrorDetail(err)) || (saved ? '取消收藏失败' : '收藏失败'));
    }
  };

  return (
    <aside
      className={`panel-preview${open ? ' expanded' : ''}${isHtml ? ' wide' : ''}${fullscreen ? ' fullscreen' : ''}`}
      aria-label="产物预览面板"
    >
      <div className="video-preview">
        <div className="video-preview-header">
          <div className="video-preview-title">
            <VideoModuleIcon />
            产物预览
            {/* 多轮产物时，原「第 N 轮产物」纯文本改为下拉选择器：
                点击展开轮次列表，点选后收起并切换预览。
                仅多轮切换能力域（非文生视频，showTurnSwitcher=false）显示。 */}
            {showTurnSwitcher && activeTurn !== null && (
              <TurnSelect
                turns={artifactTurns}
                activeTurn={activeTurn}
                filenames={turnFilenames}
                onSelect={onSelectTurn}
              />
            )}
          </div>
          <div className="video-preview-toolbar">
            {playable && (
              <button
                type="button"
                className={`btn-video-action${fullscreen ? ' active' : ''}`}
                onClick={() => setFullscreen((v) => !v)}
                aria-label={fullscreen ? '退出全屏' : '全屏预览'}
                title={fullscreen ? '退出全屏' : '全屏预览'}
              >
                {/* 全屏/还原图标随状态切换：全屏时显示收缩图标，反之显示扩张图标 */}
                {fullscreen ? (
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <polyline points="4 14 10 14 10 20" />
                    <polyline points="20 10 14 10 14 4" />
                    <line x1="14" y1="10" x2="21" y2="3" />
                    <line x1="3" y1="21" x2="10" y2="14" />
                  </svg>
                ) : (
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <polyline points="15 3 21 3 21 9" />
                    <polyline points="9 21 3 21 3 15" />
                    <line x1="21" y1="3" x2="14" y2="10" />
                    <line x1="3" y1="21" x2="10" y2="14" />
                  </svg>
                )}
                <span className="action-text">{fullscreen ? '还原' : '全屏'}</span>
              </button>
            )}
            {playable && (
              <button
                type="button"
                className={`btn-video-action${saved ? ' saved' : ''}`}
                onClick={() => void handleSave()}
                aria-label={saved ? '已收藏' : '收藏到个人空间'}
              >
                {/* 收藏后星星黄色实心点亮，未收藏为灰色空心（颜色见 demo.css .saved） */}
                <svg
                  viewBox="0 0 24 24"
                  fill={saved ? 'currentColor' : 'none'}
                  stroke="currentColor"
                  strokeWidth="2"
                >
                  <polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2" />
                </svg>
                <span className="action-text">{saved ? '已收藏' : '收藏'}</span>
              </button>
            )}
            {playable && (
              <button
                type="button"
                className="btn-video-action"
                onClick={() => downloadArtifact(sid, activeTurn, downloadName(sid, activeTurn, mediaType))}
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                  <polyline points="7 10 12 15 17 10" />
                  <line x1="12" y1="15" x2="12" y2="3" />
                </svg>
                <span className="action-text">下载</span>
              </button>
            )}
            <button
              type="button"
              className="btn-video-action"
              onClick={() => {
                // 全屏状态下点「收起」：先复位全屏，避免面板因 fullscreen
                // 仍铺满视口却因 open=false 显示「暂无产物」且按钮失效。
                setFullscreen(false);
                onClose();
              }}
              aria-label="收起预览"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <line x1="18" y1="6" x2="6" y2="18" />
                <line x1="6" y1="6" x2="18" y2="18" />
              </svg>
              <span className="action-text">收起</span>
            </button>
          </div>
        </div>

        {/* 底部轮次切换条已移除：轮次选择统一收进标题栏的 TurnSelect 下拉。
            原先此处渲染一排「第 N 轮」按钮，占一整行且轮次多时需横向滚动。 */}

        <div className="video-preview-body">
          {playable ? (
            <ArtifactView
              sid={sid}
              turnIndex={activeTurn}
              mediaType={mediaType}
              generationMode={generationMode}
              filename={turnFilenames?.[activeTurn]}
            />
          ) : (
            <Placeholder label={isVideo ? '播放' : '展示'} />
          )}
        </div>
      </div>
    </aside>
  );
}
