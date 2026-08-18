// 智能体提问卡片（ask_user_question）：以卡片形式嵌入消息流，替代模态框。
// 状态机：pending（可输入）→ answered（回显回答）/ timeout（已失效）。
// 样式沿用 ToolCallCard 的 Tailwind token（border-line / bg-raised / text-accent）。

import { useCallback, useState } from 'react';
import { CheckCircle2, Clock3, MessageCircleQuestion, Send } from 'lucide-react';
import type { QuestionMessage } from '../../types/conversation';

interface QuestionCardProps {
  message: QuestionMessage;
  /** 提交回答：返回 true 表示已发送。 */
  onSubmit: (requestId: string, answer: string) => boolean;
}

export function QuestionCard({ message, onSubmit }: QuestionCardProps) {
  const [draft, setDraft] = useState('');
  const isPending = message.status === 'pending';
  const canSubmit = isPending && draft.trim().length > 0;

  const submit = useCallback(() => {
    const text = draft.trim();
    if (!text) return;
    if (onSubmit(message.requestId, text)) {
      setDraft('');
    }
  }, [draft, message.requestId, onSubmit]);

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      submit();
    }
  };

  return (
    <div className="chat-col">
      <div
        className="border-line bg-raised/60 my-1 rounded-lg border text-sm"
        data-testid="question-card"
      >
        <div className="border-line flex items-center gap-2 border-b px-3 py-2">
          <MessageCircleQuestion size={14} className="text-accent shrink-0" />
          <span className="text-fg text-xs font-medium">智能体提问</span>
          <span className="text-muted min-w-0 flex-1" />
          {message.status === 'answered' && (
            <span className="text-ok flex items-center gap-1 text-xs">
              <CheckCircle2 size={12} /> 已提交
            </span>
          )}
          {message.status === 'timeout' && (
            <span className="text-err flex items-center gap-1 text-xs">
              <Clock3 size={12} /> 已超时
            </span>
          )}
        </div>

        <p className="text-fg whitespace-pre-wrap break-words px-3 py-2.5 leading-relaxed">
          {message.question}
        </p>

        {isPending ? (
          <div className="space-y-2 px-3 pb-3">
            <textarea
              className="border-line bg-raised text-fg placeholder:text-muted w-full resize-none rounded-md border px-2 py-1.5 text-sm outline-none focus:border-accent"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={onKeyDown}
              placeholder="输入你的回答…（Enter 提交，Shift+Enter 换行）"
              rows={2}
            />
            <div className="flex justify-end">
              <button
                type="button"
                onClick={submit}
                disabled={!canSubmit}
                className="btn-send disabled:opacity-40"
                aria-label="提交回答"
              >
                <Send size={14} /> 提交回答
              </button>
            </div>
          </div>
        ) : message.status === 'answered' && message.answer ? (
          <div className="text-fg px-3 pb-3 text-sm leading-relaxed">
            <span className="text-muted">你的回答：</span>
            {message.answer}
          </div>
        ) : null}
      </div>
    </div>
  );
}
