// 权限/编辑审批卡片（approval_request）：以卡片形式嵌入消息流，替代模态框。
// 状态机：pending（可决策）→ approved / rejected（回显决策）/ timeout（已失效）。
// 样式沿用 QuestionCard / ToolCallCard 的 Tailwind token（border-line / bg-raised / text-accent）。

import { useEffect, useState } from 'react';
import {
  Check,
  CheckCircle2,
  Clock3,
  FileDiff,
  ShieldCheck,
  X,
  XCircle,
} from 'lucide-react';
import { useConversationStore } from '../../store/conversationStore';
import type { ApprovalMessage } from '../../types/conversation';
import type { ApprovalReply } from '../../types/ws';

/** 审批超时（与后端 _ask_permission 的 wait_for 一致）。 */
const APPROVAL_TIMEOUT_MS = 300_000;
/** 剩余时间低于该阈值时倒计时转为警告色。 */
const WARN_THRESHOLD_S = 50;

interface ApprovalCardProps {
  sid: string;
  message: ApprovalMessage;
  /** 决策提交：allowed + reply（once/always/reject）。 */
  onApprove: (requestId: string, allowed: boolean, reply?: ApprovalReply) => boolean;
}

/** 基于 receivedAt 的倒计时；到期时本地兜底把卡片置为 timeout
 *  （后端 300s 自动拒绝也会推送 turn_error，双保险）。
 */
function useApprovalCountdown(sid: string, message: ApprovalMessage) {
  const [remainingS, setRemainingS] = useState(() =>
    Math.max(0, Math.ceil((message.receivedAt + APPROVAL_TIMEOUT_MS - Date.now()) / 1000)),
  );

  useEffect(() => {
    if (message.status !== 'pending') return;
    const tick = () => {
      const leftMs = message.receivedAt + APPROVAL_TIMEOUT_MS - Date.now();
      if (leftMs <= 0) {
        useConversationStore
          .getState()
          .markApprovalResolved(sid, message.requestId, 'timeout');
      } else {
        setRemainingS(Math.ceil(leftMs / 1000));
      }
    };
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [message.receivedAt, message.requestId, message.status, sid]);

  return remainingS;
}

/** diff 行配色（与旧模态框 DiffApproval 一致）。 */
function diffLineClass(line: string): string {
  if (line.startsWith('+++') || line.startsWith('---')) return 'text-muted';
  if (line.startsWith('@@')) return 'text-accent';
  if (line.startsWith('+')) return 'text-ok';
  if (line.startsWith('-')) return 'text-err';
  return 'text-fg';
}

const STATUS_LABEL: Record<string, { text: string; className: string; Icon: typeof CheckCircle2 }> = {
  approved: { text: '已批准', className: 'text-ok', Icon: CheckCircle2 },
  rejected: { text: '已拒绝', className: 'text-err', Icon: XCircle },
  timeout: { text: '已超时', className: 'text-err', Icon: Clock3 },
};

const DECISION_LABEL: Record<string, string> = {
  once: '允许一次',
  always: '始终允许',
  reject: '拒绝',
};

export function ApprovalCard({ sid, message, onApprove }: ApprovalCardProps) {
  const isPending = message.status === 'pending';
  const isDiff = message.modalKind === 'edit_diff';
  const remainingS = useApprovalCountdown(sid, message);
  const warning = isPending && remainingS <= WARN_THRESHOLD_S;
  const HeaderIcon = isDiff ? FileDiff : ShieldCheck;
  const title = isDiff ? '文件修改审批' : '权限审批';
  const diffLines = (message.diff ?? '').split('\n');

  const decide = (allowed: boolean, reply: ApprovalReply) => {
    onApprove(message.requestId, allowed, reply);
  };

  return (
    <div className="chat-col">
      <div
        // 半透明底写死字面 rgba，不用基于主题 token 的透明度工具类：后者会编译成
        // color-mix(in oklab, var(...) 60%, transparent)，老内核（Chrome 108）下
        // 构建降级为不透明实心色（值同 --app-surface-alt）。
        className="border-line bg-[rgba(245,247,250,0.6)] my-1 rounded-lg border text-sm"
        data-testid="approval-card"
      >
        {/* header：图标 + 标题 + 倒计时/状态 */}
        <div className="border-line flex items-center gap-2 border-b px-3 py-2">
          <HeaderIcon size={14} className="text-warn shrink-0" />
          <span className="text-fg text-xs font-medium">{title}</span>
          <span className="text-muted min-w-0 flex-1" />
          {isPending ? (
            <span
              className={
                warning
                  ? 'text-err flex items-center gap-1 text-xs'
                  : 'text-muted flex items-center gap-1 text-xs'
              }
            >
              <Clock3 size={12} />
              {Math.floor(remainingS / 60)}:{String(remainingS % 60).padStart(2, '0')} 后自动拒绝
            </span>
          ) : (
            (() => {
              const s = STATUS_LABEL[message.status];
              if (!s) return null;
              const { Icon, className, text } = s;
              return (
                <span className={`${className} flex items-center gap-1 text-xs`}>
                  <Icon size={12} />
                  {text}
                  {message.status === 'approved' && message.decision
                    ? `（${DECISION_LABEL[message.decision] ?? message.decision}）`
                    : ''}
                </span>
              );
            })()
          )}
        </div>

        {/* 正文 */}
        {isDiff ? (
          <div className="px-3 py-2.5">
            <p className="text-fg text-sm font-medium">请求修改文件</p>
            <p className="text-muted mt-1 break-all font-mono text-xs leading-snug">
              {message.path ?? '未知路径'}
            </p>
            <p className="mt-1.5 text-xs">
              <span className="text-ok">+{message.added ?? 0}</span>{' '}
              <span className="text-err">-{message.removed ?? 0}</span>
            </p>
            {message.diff && (
              <pre
                className="bg-base border-line mt-2.5 max-h-64 overflow-auto rounded-lg border p-3 text-xs leading-6"
                data-testid="approval-diff"
              >
                {diffLines.map((line, i) => (
                  <div key={i} className={diffLineClass(line)}>
                    {line || ' '}
                  </div>
                ))}
              </pre>
            )}
          </div>
        ) : (
          <div className="flex items-start gap-3 px-3 py-2.5">
            <ShieldCheck size={18} className="text-warn mt-0.5 shrink-0" />
            <div className="min-w-0">
              <p className="text-fg text-sm leading-relaxed font-medium">
                工具{' '}
                <code className="bg-base border-line rounded px-1.5 py-0.5 font-mono text-xs">
                  {message.toolName ?? '未知工具'}
                </code>{' '}
                请求执行权限
              </p>
              {message.reason && (
                <p className="text-muted mt-2 text-xs leading-relaxed break-words">
                  {message.reason}
                </p>
              )}
            </div>
          </div>
        )}

        {/* 决策区（pending 时展示；已决策则回显决策文本） */}
        {isPending ? (
          <div className="flex flex-wrap justify-end gap-2 px-3 pb-3">
            <button
              type="button"
              onClick={() => decide(false, 'reject')}
              // hover 淡红底写死字面 rgba（理由同上）：红色主题 token 的透明度变体
              // 在老内核会降级为实心 --app-error，红底红字导致按钮文字不可见。
              className="border-line text-err hover:bg-[rgba(220,38,38,0.1)] flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-sm"
            >
              <X size={14} />
              拒绝
            </button>
            <button
              type="button"
              onClick={() => decide(true, 'always')}
              className="border-line text-fg hover:bg-raised rounded-lg border px-3 py-1.5 text-sm"
            >
              始终允许
            </button>
            <button
              type="button"
              onClick={() => decide(true, 'once')}
              className="bg-accent text-accent-fg flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm"
            >
              <Check size={14} />
              {isDiff ? '允许本次修改' : '允许一次'}
            </button>
          </div>
        ) : message.status === 'approved' && message.decision ? (
          <div className="text-fg px-3 pb-3 text-xs leading-relaxed">
            <span className="text-muted">你的决策：</span>
            {DECISION_LABEL[message.decision] ?? message.decision}
          </div>
        ) : null}
      </div>
    </div>
  );
}
