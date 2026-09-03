// 智能体提问卡片（ask_user_question）—— 样式对齐「智能体提问框简洁版.html」：
//   16px 圆角白卡 + 大阴影；标题栏（accent 渐变底 + 40px 圆角头像方块 +
//   标题 + 状态 badge）；问题正文；灰底回答区（圆角输入框 + accent 提交按钮 +
//   Enter 快捷键提示）。
// 内容维持现有：正文直接渲染后端返回的 question 字符串（可能自带编号选项，
// 也可能是普通问句，不做拆分）；answered / timeout 状态回显保留。
// 色值取自原型 :root，与 HtmlPreview / ProcessGroup 同一策略（独立视觉区）。

import { useCallback, useState } from 'react';
import { Check, CheckCircle2, Clock3, Send, Box } from 'lucide-react';
import type { QuestionMessage } from '../../types/conversation';

/** 提问卡片色板（智能体提问框简洁版.html :root）。 */
const ASK_COLOR = {
  surface: '#ffffff',
  surface2: '#f7f8fa',
  border: '#e7e8ec',
  borderStrong: '#d6d8dd',
  text1: '#1c1f26',
  text2: '#5f6472',
  text3: '#9aa0ad',
  accent: '#3d6ef7',
  accentSoft: '#eef2ff',
  accentHover: '#315ee0',
  green: '#16a34a',
  red: '#dc2626',
  radius: 16,
} as const;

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
        data-testid="question-card"
        style={{
          background: ASK_COLOR.surface,
          border: `1px solid ${ASK_COLOR.border}`,
          borderRadius: ASK_COLOR.radius,
          boxShadow: '0 10px 30px rgba(22,28,45,0.10)',
          overflow: 'hidden',
        }}
      >
        {/* 标题栏（原型 .ask-header：accent-soft → 白渐变） */}
        <div
          className="flex items-center"
          style={{
            gap: 10,
            padding: '11px 16px',
            borderBottom: `1px solid ${ASK_COLOR.border}`,
            background: `linear-gradient(135deg, ${ASK_COLOR.accentSoft} 0%, #fff 100%)`,
          }}
        >
          {/* 智能体提问 = 智能体头像同款：紫罗兰渐变圆角方 + 顶部高光 + 魔方
              图标（与消息流 Avatar agent 视觉一致；尺寸 28 对齐原型 .ask-ico） */}
          <div
            className="relative flex flex-none items-center justify-center"
            style={{
              width: 28,
              height: 28,
              borderRadius: 9,
              background: 'linear-gradient(135deg, #8b5cf6 0%, #6366f1 100%)',
              color: '#fff',
              boxShadow: '0 3px 8px rgba(139,92,246,0.35)',
              isolation: 'isolate',
              overflow: 'hidden',
            }}
          >
            {/* 顶部高光（原型 .ask-ico::before） */}
            <span
              aria-hidden
              style={{
                position: 'absolute',
                inset: 0,
                background:
                  'radial-gradient(circle at 30% 20%, rgba(255,255,255,0.25) 0%, transparent 50%)',
                zIndex: 1,
              }}
            />
            <Box size={16} strokeWidth={2.2} style={{ position: 'relative', zIndex: 2 }} />
          </div>
          <div className="min-w-0 flex-1">
            <div className="flex items-center" style={{ gap: 8 }}>
              <span style={{ fontSize: 13.5, fontWeight: 600, color: ASK_COLOR.text1 }}>
                智能体提问
              </span>
              {/* 状态 badge（原型 .badge） */}
              {isPending && (
                <span
                  style={{
                    fontSize: 10.5,
                    fontWeight: 600,
                    padding: '1px 8px',
                    borderRadius: 999,
                    background: ASK_COLOR.accent,
                    color: '#fff',
                  }}
                >
                  待回答
                </span>
              )}
              {message.status === 'answered' && (
                <span className="flex items-center" style={{ gap: 4, fontSize: 11.5, fontWeight: 600, color: ASK_COLOR.green }}>
                  <CheckCircle2 size={12} /> 已提交
                </span>
              )}
              {message.status === 'timeout' && (
                <span className="flex items-center" style={{ gap: 4, fontSize: 11.5, fontWeight: 600, color: ASK_COLOR.red }}>
                  <Clock3 size={12} /> 已超时
                </span>
              )}
            </div>
          </div>
        </div>

        {/* 问题正文（原型 .ask-body .question-text） */}
        <div style={{ padding: '16px 20px 14px' }}>
          <p
            style={{
              fontSize: 14,
              lineHeight: 1.8,
              color: ASK_COLOR.text2,
              whiteSpace: 'pre-wrap',
              wordBreak: 'break-word',
            }}
          >
            {message.question}
          </p>
        </div>

        {/* 回答区（原型 .answer-section：灰底 + 顶部分隔） */}
        {isPending ? (
          <div
            style={{
              padding: '14px 20px 18px',
              borderTop: `1px solid ${ASK_COLOR.border}`,
              background: ASK_COLOR.surface2,
            }}
          >
            <div className="flex items-end" style={{ gap: 10 }}>
              <textarea
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                onKeyDown={onKeyDown}
                placeholder="输入你的回答…"
                aria-label="回答"
                style={{
                  flex: 1,
                  minHeight: 44,
                  maxHeight: 132,
                  padding: '10px 14px',
                  border: `1px solid ${ASK_COLOR.borderStrong}`,
                  borderRadius: 11,
                  background: ASK_COLOR.surface,
                  fontSize: 14,
                  lineHeight: 1.6,
                  color: ASK_COLOR.text1,
                  fontFamily: 'inherit',
                  resize: 'none',
                  outline: 'none',
                  transition: 'border-color .15s, box-shadow .15s',
                }}
                onFocus={(e) => {
                  e.currentTarget.style.borderColor = ASK_COLOR.accent;
                  e.currentTarget.style.boxShadow = `0 0 0 3px ${ASK_COLOR.accentSoft}`;
                }}
                onBlur={(e) => {
                  e.currentTarget.style.borderColor = ASK_COLOR.borderStrong;
                  e.currentTarget.style.boxShadow = 'none';
                }}
              />
              <button
                type="button"
                onClick={submit}
                disabled={!canSubmit}
                className="flex flex-none items-center justify-center"
                style={{
                  height: 44,
                  padding: '0 20px',
                  border: 'none',
                  borderRadius: 11,
                  gap: 7,
                  fontSize: 13.5,
                  fontWeight: 600,
                  fontFamily: 'inherit',
                  cursor: canSubmit ? 'pointer' : 'not-allowed',
                  color: '#fff',
                  background: canSubmit ? ASK_COLOR.accent : ASK_COLOR.borderStrong,
                  transition: 'all .15s',
                }}
                onMouseEnter={(e) => {
                  if (canSubmit) {
                    e.currentTarget.style.background = ASK_COLOR.accentHover;
                    e.currentTarget.style.transform = 'translateY(-1px)';
                    e.currentTarget.style.boxShadow = '0 6px 16px rgba(61,110,247,.35)';
                  }
                }}
                onMouseLeave={(e) => {
                  if (canSubmit) {
                    e.currentTarget.style.background = ASK_COLOR.accent;
                    e.currentTarget.style.transform = 'none';
                    e.currentTarget.style.boxShadow = 'none';
                  }
                }}
              >
                <Send size={14} />
                提交回答
              </button>
            </div>
            {/* 快捷键提示（原型 .input-hint） */}
            <div
              className="flex items-center"
              style={{ marginTop: 9, fontSize: 12, color: ASK_COLOR.text3, gap: 6 }}
            >
              <kbd
                style={{
                  background: ASK_COLOR.surface,
                  border: `1px solid ${ASK_COLOR.border}`,
                  borderRadius: 4,
                  padding: '0 6px',
                  fontSize: 11,
                  color: ASK_COLOR.text2,
                }}
              >
                Enter
              </kbd>
              提交，
              <kbd
                style={{
                  background: ASK_COLOR.surface,
                  border: `1px solid ${ASK_COLOR.border}`,
                  borderRadius: 4,
                  padding: '0 6px',
                  fontSize: 11,
                  color: ASK_COLOR.text2,
                }}
              >
                Shift
              </kbd>
              +
              <kbd
                style={{
                  background: ASK_COLOR.surface,
                  border: `1px solid ${ASK_COLOR.border}`,
                  borderRadius: 4,
                  padding: '0 6px',
                  fontSize: 11,
                  color: ASK_COLOR.text2,
                }}
              >
                Enter
              </kbd>
              换行
            </div>
          </div>
        ) : message.status === 'answered' && message.answer ? (
          /* 已答复回显：保持同卡灰底区，弱化展示（原型未含，延续原逻辑） */
          <div
            style={{
              padding: '14px 20px 18px',
              borderTop: `1px solid ${ASK_COLOR.border}`,
              background: ASK_COLOR.surface2,
            }}
          >
            <div className="flex items-start" style={{ gap: 8 }}>
              <Check
                size={15}
                className="mt-[3px] flex-none"
                style={{ color: ASK_COLOR.green }}
              />
              <p
                style={{
                  fontSize: 13.5,
                  lineHeight: 1.7,
                  color: ASK_COLOR.text1,
                  whiteSpace: 'pre-wrap',
                  wordBreak: 'break-word',
                }}
              >
                {message.answer}
              </p>
            </div>
          </div>
        ) : null}
      </div>
    </div>
  );
}
