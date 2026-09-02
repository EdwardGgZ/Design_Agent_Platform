import { memo, useState } from 'react';
import {
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  CircleHelp,
  Loader2,
  Wrench,
  XCircle,
} from 'lucide-react';
import type { ToolCall } from '../../types/conversation';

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

/** 从技能调用输入中提取可读技能名（openharness skill 工具常见字段）。 */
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

const StatusIcon = ({ status }: { status: ToolCall['status'] }) => {
  switch (status) {
    case 'running':
      return <Loader2 size={12} className="text-accent shrink-0 animate-spin" />;
    case 'success':
      return <CheckCircle2 size={12} className="text-ok shrink-0" />;
    case 'error':
      return <XCircle size={12} className="text-err shrink-0" />;
    case 'unknown':
      return <CircleHelp size={12} className="text-muted shrink-0" />;
    default:
      return null;
  }
};

/**
 * 工具/技能调用卡片：折叠时显示名称 + 状态，点击可展开查看
 * 详细操作步骤（输入参数、执行结果）。
 */
export const ToolCallCard = memo(function ToolCallCard({ toolCall }: { toolCall: ToolCall }) {
  const [expanded, setExpanded] = useState(false);
  const skill = toolCall.toolName === 'skill' ? skillName(toolCall.input) : null;
  const inputText = formatInput(toolCall.input);
  const hasDetails = inputText != null || (toolCall.output != null && toolCall.output.length > 0);

  return (
    <div className="border-line bg-raised/60 my-1 rounded-lg border text-xs" data-testid="tool-card">
      <button
        type="button"
        onClick={() => hasDetails && setExpanded(v => !v)}
        aria-expanded={expanded}
        className="flex w-full cursor-pointer items-center gap-2 px-2.5 py-1.5 text-left"
      >
        <Wrench size={12} className="text-muted shrink-0" />
        <span className="text-fg font-medium">{toolLabel(toolCall.toolName)}</span>
        {skill && <span className="text-accent min-w-0 truncate">· {skill}</span>}
        <span className="text-muted min-w-0 flex-1" />
        {hasDetails &&
          (expanded ? (
            <ChevronUp size={12} className="text-muted shrink-0" />
          ) : (
            <ChevronDown size={12} className="text-muted shrink-0" />
          ))}
        <StatusIcon status={toolCall.status} />
      </button>
      {expanded && (
        <div className="border-line space-y-2 border-t px-2.5 py-2">
          {inputText && (
            <div>
              <div className="text-muted mb-0.5">详细操作步骤</div>
              <pre className="bg-raised text-fg overflow-x-auto whitespace-pre-wrap break-all rounded p-1.5">
                {inputText}
              </pre>
            </div>
          )}
          {toolCall.output && (
            <div>
              <div className="text-muted mb-0.5">执行结果</div>
              <pre className="bg-raised text-fg max-h-48 overflow-auto whitespace-pre-wrap break-all rounded p-1.5">
                {toolCall.output}
              </pre>
            </div>
          )}
        </div>
      )}
    </div>
  );
});
