// 工具/技能调用卡片 —— 样式对齐「执行步骤列表优化.html」的 step-item：
//   32×32 圆角分类图标 + 名称 + 分类标签 + 22×22 圆形状态徽标，
//   展开后以白底 detail-block 呈现输入与输出。
// 内容维持原有：工具中文标签（TOOL_LABELS）、技能名、输入/输出文本与
// 「详细操作步骤 / 执行结果」文案；不新增耗时、diff 等无数据支撑的字段。
//
// 样式取自原型精确色值（未走 --app-* 令牌），与 HtmlPreview 的 PROTO_COLOR
// 同一策略：预览与执行过程为独立视觉区。集中定义在 STEP_COLOR / CATEGORIES
// 便于整体维护；hover 用 Tailwind arbitrary 变体实现（内联 style 无法表达）。

import { memo, useState } from 'react';
import {
  Bot,
  Check,
  ChevronDown,
  Eye,
  Loader2,
  Pencil,
  Search,
  Sparkles,
  Terminal,
  X,
  type LucideIcon,
} from 'lucide-react';
import type { ToolCall } from '../../types/conversation';
import { skillDisplayName } from '../../utils/skillNames';

/** 工具名 → 展示标签。未列入表的不暴露：仅给无法识别的工具一个中性标签。 */
const TOOL_LABELS: Record<string, string> = {
  skill: '调用设计技能',
  bash: '执行命令',
  write: '写入文件',
  write_file: '写入文件',
  edit: '编辑文件',
  edit_file: '编辑文件',
  agent: '委派子任务',
};

function toolLabel(name: string): string {
  return TOOL_LABELS[name] ?? '处理中';
}

/** 从技能调用输入中提取原始技能名（openharness skill 工具常见字段）。
 *  展示前必须经 skillDisplayName 映射：原始技能名不直接暴露。 */
function skillName(input: Record<string, unknown> | null): string | null {
  if (!input) return null;
  const raw = input.skill ?? input.name ?? input.skill_name;
  return typeof raw === 'string' && raw.trim() ? raw : null;
}

/** 只读类内部操作（文件浏览/搜索等）不进入对话流 —— 调用方过滤用。 */
export const HIDDEN_TOOLS: ReadonlySet<string> = new Set([
  'read',
  'read_file',
  'glob',
  'grep',
  'view_image',
  'todo',
  'ask_user_question',
]);

/** 原型（执行步骤列表优化.html :root）色板。 */
export const STEP_COLOR = {
  surface: '#ffffff',
  surface2: '#f7f8fa',
  border: '#e7e8ec',
  text1: '#1c1f26',
  text2: '#5f6472',
  text3: '#9aa0ad',
  accent: '#3d6ef7',
  green: '#16a34a',
  red: '#dc2626',
} as const;

/**
 * 尺寸表：原型按 960px 独立卡片设计，直接嵌入 860px 对话列偏大，
 * 故整体等比缩小一档（图标 32→26、行内边距 22→16、字号 14→13）。
 * 集中在此便于统一调整，比例关系与原型一致。
 */
const SIZE = {
  /** 分类图标边长 */
  icon: 26,
  /** 图标圆角 */
  iconRadius: 8,
  /** 状态徽标边长 */
  status: 20,
  /** 行左右内边距 */
  padX: 16,
  /** 行上下内边距 */
  padY: 10,
  /** 名称字号 */
  nameFont: 13,
  /** 元信息字号 */
  metaFont: 11,
  /** 展开后详情区左内缩（对齐图标右侧）：padX + icon + 间隙 10 */
  detailPadLeft: 52,
  /** 详情块圆角 */
  detailRadius: 9,
  /** 详情块内边距 */
  detailPad: 10,
  /** 详情正文字号 */
  detailFont: 11.5,
  /** 详情区最大高度（超出滚动） */
  detailMaxH: 168,
} as const;

/** 等宽字体栈（原型 --mono）。 */
const MONO = '"SF Mono","Cascadia Code","Fira Code",Consolas,Menlo,monospace';

/** 分类：决定图标与标签配色（原型 .step-ico / .tag 的 cmd / edit / read / search）。 */
type Category = 'cmd' | 'edit' | 'read' | 'search' | 'skill' | 'agent';

const CATEGORIES: Record<Category, { label: string; bg: string; fg: string; Icon: LucideIcon }> = {
  cmd: { label: '命令', bg: '#eef2ff', fg: '#3d6ef7', Icon: Terminal },
  edit: { label: '编辑', bg: '#fef6e6', fg: '#f59e0b', Icon: Pencil },
  read: { label: '读取', bg: '#e8f5e9', fg: '#2e7d32', Icon: Eye },
  search: { label: '搜索', bg: '#f3e8ff', fg: '#7c3aed', Icon: Search },
  skill: { label: '技能', bg: '#eef2ff', fg: '#3d6ef7', Icon: Sparkles },
  agent: { label: '委派', bg: '#f3e8ff', fg: '#7c3aed', Icon: Bot },
};

/** 工具名 → 分类（仅影响图标与配色；展示文案沿用 TOOL_LABELS）。 */
function toolCategory(name: string): Category {
  if (name === 'skill') return 'skill';
  if (name === 'agent') return 'agent';
  if (name === 'bash') return 'cmd';
  if (name === 'write' || name === 'write_file' || name === 'edit' || name === 'edit_file') {
    return 'edit';
  }
  if (name === 'read' || name === 'read_file' || name === 'view_image') return 'read';
  if (name === 'glob' || name === 'grep') return 'search';
  return 'cmd';
}

/** 状态徽标配色（原型 .status.success / .running / .failed）。 */
const STATUS_STYLE: Record<ToolCall['status'], { bg: string; fg: string }> = {
  success: { bg: '#eafaf0', fg: '#16a34a' },
  running: { bg: '#eef2ff', fg: '#3d6ef7' },
  error: { bg: '#fdecec', fg: '#dc2626' },
  // 原型无此态（轮次中断/无结果返回）；用中性灰，与 text-3 一致
  unknown: { bg: '#f0f2f5', fg: '#9aa0ad' },
};

/** 工具输入序列化为可读文本；无内容返回 null。 */
function formatInput(input: Record<string, unknown> | null): string | null {
  if (!input) return null;
  if (Object.keys(input).length === 0) return null;
  try {
    return JSON.stringify(input, null, 2);
  } catch {
    return null;
  }
}

/** 状态徽标：22×22 圆形底 + 居中图标（原型 .status）。 */
function StatusBadge({ status }: { status: ToolCall['status'] }) {
  const st = STATUS_STYLE[status];
  return (
    <div
      className="flex flex-none items-center justify-center"
      style={{
        width: SIZE.status,
        height: SIZE.status,
        borderRadius: '50%',
        background: st.bg,
        color: st.fg,
      }}
    >
      {status === 'running' && <Loader2 size={12} className="animate-spin" />}
      {status === 'success' && <Check size={12} strokeWidth={3} />}
      {status === 'error' && <X size={12} strokeWidth={3} />}
      {status === 'unknown' && <span style={{ fontSize: 12, fontWeight: 700 }}>?</span>}
    </div>
  );
}

/** 详情块：白底卡片 + 小标签 + 等宽文本（原型 .detail-block）。 */
function DetailBlock({ label, text }: { label: string; text: string }) {
  return (
    <div
      style={{
        marginTop: 8,
        background: STEP_COLOR.surface,
        border: `1px solid ${STEP_COLOR.border}`,
        borderRadius: SIZE.detailRadius,
        padding: `${SIZE.detailPad}px 12px`,
      }}
    >
      <div
        style={{
          fontSize: 10.5,
          fontWeight: 600,
          color: STEP_COLOR.text3,
          letterSpacing: 0.5,
          marginBottom: 5,
        }}
      >
        {label}
      </div>
      <pre
        style={{
          margin: 0,
          fontFamily: MONO,
          fontSize: SIZE.detailFont,
          lineHeight: 1.6,
          color: STEP_COLOR.text2,
          whiteSpace: 'pre-wrap',
          wordBreak: 'break-all',
          // 输出可能很长：限高内滚动，避免撑爆对话区
          maxHeight: SIZE.detailMaxH,
          overflow: 'auto',
        }}
      >
        {text}
      </pre>
    </div>
  );
}

/**
 * 工具/技能调用卡片：折叠时显示图标 + 名称 + 分类标签 + 状态，
 * 点击可展开查看详细操作步骤（输入参数）与执行结果。
 */
export const ToolCallCard = memo(function ToolCallCard({ toolCall }: { toolCall: ToolCall }) {
  const [expanded, setExpanded] = useState(false);
  const cat = CATEGORIES[toolCategory(toolCall.toolName)];
  const CatIcon = cat.Icon;
  const skill = toolCall.toolName === 'skill' ? skillDisplayName(skillName(toolCall.input)) : null;
  const inputText = formatInput(toolCall.input);
  const hasDetails = inputText != null || (toolCall.output != null && toolCall.output.length > 0);

  return (
    // 分隔线走 Tailwind 类而非内联 style：容器可用
    // [&>*:last-child]:border-b-0 去掉末项边框（内联样式无法被选择器覆盖）
    <div
      data-testid="tool-card"
      className="border-b border-[#e7e8ec] transition-colors hover:bg-[#f7f8fa]"
    >
      <button
        type="button"
        onClick={() => hasDetails && setExpanded((v) => !v)}
        aria-expanded={expanded}
        className="flex w-full items-center text-left"
        style={{
          gap: 12,
          padding: `${SIZE.padY}px ${SIZE.padX}px`,
          background: 'transparent',
          cursor: 'pointer',
        }}
      >
        {/* 分类图标（原型 .step-ico，等比缩至 26） */}
        <div
          className="flex flex-none items-center justify-center"
          style={{
            width: SIZE.icon,
            height: SIZE.icon,
            borderRadius: SIZE.iconRadius,
            background: cat.bg,
            color: cat.fg,
          }}
        >
          <CatIcon size={14} />
        </div>

        <div className="min-w-0 flex-1">
          {/* 名称：沿用原中文标签 */}
          <div
            className="flex items-center gap-2"
            style={{ fontSize: SIZE.nameFont, fontWeight: 600, color: STEP_COLOR.text1 }}
          >
            {toolLabel(toolCall.toolName)}
          </div>
          {/* 元信息：分类标签（原型 .tag）+ 技能名（沿用原内容） */}
          <div
            className="flex items-center gap-2"
            style={{ marginTop: 1, fontSize: SIZE.metaFont, color: STEP_COLOR.text3 }}
          >
            <span
              style={{
                padding: '0 6px',
                borderRadius: 5,
                fontSize: 10.5,
                fontWeight: 500,
                background: cat.bg,
                color: cat.fg,
              }}
            >
              {cat.label}
            </span>
            {skill && <span className="truncate" style={{ color: STEP_COLOR.accent }}>{skill}</span>}
          </div>
        </div>

        {/* 展开指示（原型 .chevron：展开时旋转 180° 并变 accent 色） */}
        <span
          className="flex flex-none"
          style={{
            color: expanded ? STEP_COLOR.accent : STEP_COLOR.text3,
            transform: expanded ? 'rotate(180deg)' : 'none',
            transition: 'transform .2s, color .2s',
          }}
        >
          <ChevronDown size={13} />
        </span>

        <StatusBadge status={toolCall.status} />
      </button>

      {/* 详情（原型 .step-detail：次级底色，内缩对齐图标右侧） */}
      {expanded && (
        <div
          style={{
            background: STEP_COLOR.surface2,
            // 左内缩对齐图标右侧：padX + icon + 间隙
            padding: `0 ${SIZE.padX}px 12px ${SIZE.detailPadLeft}px`,
          }}
        >
          {inputText && <DetailBlock label="详细操作步骤" text={inputText} />}
          {toolCall.output && <DetailBlock label="执行结果" text={toolCall.output} />}
        </div>
      )}
    </div>
  );
});
