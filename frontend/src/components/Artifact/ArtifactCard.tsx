// 消息内嵌产物：文件卡片（对齐「文件卡片优化.html」）。
// 产物在对话中不再内嵌大预览，统一收敛为一张文件卡片：
//   文件图标（按媒体类型取色）+ 「第 N 轮」+ 类型描述
//   + [预览][下载] 按钮；点击卡片/预览按钮 → 打开右栏详情预览。
// 渲染逻辑：mediaType 由 AgentRegistry.artifactMediaTypes 派生，
// 决定图标与描述（video / image / html 三域）。

import type { CSSProperties, ReactElement } from 'react';
import { Eye, FileArchive, FileCode2, FileImage, FileVideo2 } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { downloadArtifact } from '../../api/sessions';

export interface ArtifactCardProps {
  sid: string;
  turnIndex: number;
  /**
   * 展示用产物序号（第 N 轮）—— 由上层按产物序列（artifactTurns）计算，
   * 避免直接拿会话 turnIndex+1 误导用户（部分轮不产出产物）。缺省回退 turnIndex+1。
   */
  round?: number;
  /** 产物媒体类型（默认 video/mp4，由上层按能力域派生）。 */
  mediaType?: string;
  /** 产物真实文件名（WS complete 帧 / 历史回显下发）；缺省回退「第 N 轮」。 */
  filename?: string | null;
  /** 点击卡片/预览按钮打开右栏详情预览。 */
  onOpen?: (turnIndex: number) => void;
  /**
   * 内嵌模式（放在智能体正文气泡内展示）：去掉独立卡片的边框/背景/阴影/限宽，
   * 以顶部分隔线 + 紧凑行呈现，与气泡融为一体（对话内产物随文本同框）。
   */
  embedded?: boolean;
}

/** 按媒体类型派生图标、取色与类型描述。 */
function fileMeta(mediaType?: string): { Icon: LucideIcon; desc: string; color: string; bg: string } {
  if (mediaType?.startsWith('video/')) {
    return {
      Icon: FileVideo2,
      desc: '视频 · mp4',
      color: '#7c3aed',
      bg: 'linear-gradient(135deg, #f3e8ff 0%, #ede9fe 100%)',
    };
  }
  if (mediaType?.startsWith('image/')) {
    return {
      Icon: FileImage,
      desc: '图片 · SVG',
      color: '#f59e0b',
      bg: 'linear-gradient(135deg, #fef3c7 0%, #fde68a 100%)',
    };
  }
  if (mediaType?.startsWith('text/html')) {
    return {
      Icon: FileCode2,
      desc: '网页原型 · HTML',
      color: '#3d6ef7',
      bg: 'linear-gradient(135deg, #f0f4ff 0%, #e0e8ff 100%)',
    };
  }
  return {
    Icon: FileArchive,
    desc: '产物文件',
    color: '#64748b',
    bg: 'linear-gradient(135deg, #f1f5f9 0%, #e2e8f0 100%)',
  };
}

export function ArtifactCard({
  sid,
  turnIndex,
  round,
  mediaType,
  filename,
  onOpen,
  embedded = false,
}: ArtifactCardProps): ReactElement {
  const { Icon, desc, color, bg } = fileMeta(mediaType);
  const openPreview = () => onOpen?.(turnIndex);
  // 展示序号优先用「第 N 轮」（产物序列位置）；缺省回退会话轮次。
  const n = round ?? turnIndex + 1;
  // 主标题优先真实文件名；缺省回退轮次文案（旧消息/帧未带 filename）。
  const title = filename ?? `第 ${n} 轮`;
  // 副标题：有文件名时仅类型描述（不重复「第 N 轮」）；无文件名时带序号区分同名产物。
  const sub = filename ? desc : `第 ${n} 轮 · ${desc}`;

  // 独立模式：对齐「文件卡片优化.html」，限宽 520 + 白底圆角边框；
  // embedded：产物区嵌在智能体正文气泡内 —— 浅灰圆角底（区别于正文白底）、
  // 紧凑单行（36px 图标 + 名称/类型并排一行），整体比正文矮、更像「附件条」。
  const iconSize = embedded ? 36 : 46;
  // 预览/下载按钮尺寸：embedded 更小以贴合附件条
  const btnSize = embedded ? 30 : 36;
  const btnIcon = embedded ? 14 : 17;
  const cardStyle: CSSProperties = embedded
    ? {
        cursor: 'pointer',
        marginTop: 10,
        background: '#f6f8fa',
        borderRadius: 10,
        padding: '7px 12px',
      }
    : {
        maxWidth: 520,
        boxShadow: '0 2px 8px rgba(22,28,45,0.06)',
        cursor: 'pointer',
      };

  return (
    <div
      className={
        embedded
          ? 'group flex w-full items-center gap-3'
          : 'group mt-1 flex w-full items-center gap-4 rounded-2xl border border-[#e7e8ec] bg-white px-4 py-3.5 transition-all duration-200 hover:-translate-y-px'
      }
      style={cardStyle}
      data-testid="artifact-card"
      onClick={openPreview}
      onKeyDown={(e) => {
        if (e.key === 'Enter') openPreview();
      }}
      role="button"
      tabIndex={0}
      aria-label={`展开第 ${n} 轮预览`}
    >
        {/* 文件图标 */}
        <div
          className="flex flex-none items-center justify-center"
          style={{
            width: iconSize,
            height: iconSize,
            borderRadius: 10,
            background: bg,
            color,
          }}
        >
          <Icon size={iconSize * 0.5} strokeWidth={1.9} />
        </div>

        {/* 文件信息：第 N 轮产物 + 类型描述。
            embedded 紧凑模式并排单行（名称+desc 同行省略）；独立模式两行。 */}
        <div className="min-w-0 flex-1">
          {embedded ? (
            <div className="flex items-baseline gap-2">
              <span className="truncate" style={{ fontSize: 13, fontWeight: 600, color: '#1c1f26' }}>
                {title}
              </span>
              <span className="truncate" style={{ fontSize: 11.5, color: '#9aa0ad' }}>
                · {sub}
              </span>
            </div>
          ) : (
            <>
              <div className="flex items-center gap-2">
                <span
                  className="truncate"
                  style={{ fontSize: 14, fontWeight: 600, color: '#1c1f26' }}
                >
                  {title}
                </span>
              </div>
              <div className="mt-0.5 truncate" style={{ fontSize: 12, color: '#9aa0ad' }}>
                {sub}
              </div>
            </>
          )}
        </div>

        {/* 预览 / 下载按钮 */}
        <div className="flex flex-none items-center gap-2">
          <button
            type="button"
            title="预览文件"
            aria-label="预览文件"
            onClick={(e) => {
              e.stopPropagation();
              openPreview();
            }}
            className="flex items-center justify-center transition-all duration-150 active:scale-95"
            style={{
              width: btnSize,
              height: btnSize,
              borderRadius: 10,
              border: '1px solid #e7e8ec',
              background: '#f7f8fa',
              color: '#5f6472',
            }}
            onMouseEnter={(e) => {
              e.currentTarget.style.background = '#3d6ef7';
              e.currentTarget.style.borderColor = '#3d6ef7';
              e.currentTarget.style.color = '#fff';
            }}
            onMouseLeave={(e) => {
              e.currentTarget.style.background = '#f7f8fa';
              e.currentTarget.style.borderColor = '#e7e8ec';
              e.currentTarget.style.color = '#5f6472';
            }}
          >
            <Eye size={btnIcon} />
          </button>
          <button
            type="button"
            title="下载文件"
            aria-label="下载文件"
            onClick={(e) => {
              e.stopPropagation();
              downloadArtifact(sid, turnIndex);
            }}
            className="flex items-center justify-center transition-all duration-150 active:scale-95"
            style={{
              width: btnSize,
              height: btnSize,
              borderRadius: 10,
              border: '1px solid #e7e8ec',
              background: '#f7f8fa',
              color: '#5f6472',
            }}
            onMouseEnter={(e) => {
              e.currentTarget.style.background = '#3d6ef7';
              e.currentTarget.style.borderColor = '#3d6ef7';
              e.currentTarget.style.color = '#fff';
            }}
            onMouseLeave={(e) => {
              e.currentTarget.style.background = '#f7f8fa';
              e.currentTarget.style.borderColor = '#e7e8ec';
              e.currentTarget.style.color = '#5f6472';
            }}
          >
            <svg width={btnIcon} height={btnIcon} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
              <polyline points="7 10 12 15 17 10" />
              <line x1="12" y1="15" x2="12" y2="3" />
            </svg>
          </button>
        </div>
      </div>
  );
}
