// 输入栏（task 8.7）：多行输入 + Enter 发送 + Shift+Enter 换行 +
// `/` 命令补全 + 上下箭头历史导航 + 执行中显示中断按钮。
// 结构对齐 demo chat-input-box（输入区 + 底部工具行），tools 插槽承载
// 模块级工具按钮（模型切换 / 上传等，spec design-agent-video）。

import type { ReactNode } from 'react';
import { useEffect, useRef, useState } from 'react';
import { CircleStop, HelpCircle, SendHorizontal, Square, Trash2, X } from 'lucide-react';
import { MAX_INPUT_LENGTH } from '../../utils/constants';
import { SLASH_COMMANDS } from '../../utils/slashCommands';
import './inputCommand.css';

/** 命令补全面板样式（对齐「斜杠命令下拉框优化.html」）：白底 14px 圆角大阴影、
 *  头部浅灰条 + 分色 30×30 图标 + 分组。组名/命令项内容沿用现有命令表，不搬原型文案。 */
const CMD_ICON: Record<string, { Icon: typeof Square; kind: string }> = {
  '/interrupt': { Icon: Square, kind: 'interrupt' },
  '/clear': { Icon: Trash2, kind: 'clear' },
  '/close': { Icon: X, kind: 'close' },
  '/help': { Icon: HelpCircle, kind: 'help' },
};
/** 命令分组（原型「会话控制 / 系统」）；组内无匹配项时整组不渲染。 */
const CMD_GROUPS: { label: string; commands: string[] }[] = [
  { label: '会话控制', commands: ['/interrupt', '/clear', '/close'] },
  { label: '系统', commands: ['/help'] },
];

export interface InputBarProps {
  disabled: boolean;
  turnActive: boolean;
  history: string[];
  onSubmit: (text: string) => boolean;
  onInterrupt: () => void;
  placeholder?: string;
  /** 底部工具行左侧插槽（模型切换 / 执行策略 / 上传按钮等）。 */
  tools?: ReactNode;
  /** 输入区顶部插槽（已上传文档附件卡等，位于输入文本上方）。 */
  topSlot?: ReactNode;
  /** 外部预填（「编辑重试」）：nonce 变化时填入 text 并聚焦光标置尾。 */
  prefill?: { text: string; nonce: number } | null;
}

export function InputBar({
  disabled,
  turnActive,
  history,
  onSubmit,
  onInterrupt,
  placeholder,
  tools,
  topSlot,
  prefill,
}: InputBarProps) {
  const [text, setText] = useState('');
  // -1 = 未处于历史导航；否则为 history 下标
  const [historyIndex, setHistoryIndex] = useState(-1);
  const [draftBeforeHistory, setDraftBeforeHistory] = useState('');
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  // `/` 命令补全候选
  const slashMatches =
    text.startsWith('/') && !text.includes(' ')
      ? SLASH_COMMANDS.filter((c) => c.command.startsWith(text))
      : [];
  const [slashIndex, setSlashIndex] = useState(0);

  useEffect(() => {
    setSlashIndex(0);
  }, [text]);

  // 外部预填（编辑重试）：nonce 变化 → 填入并聚焦、光标置尾
  useEffect(() => {
    if (!prefill || prefill.nonce === 0) return;
    setText(prefill.text);
    setHistoryIndex(-1);
    const el = textareaRef.current;
    if (el) {
      el.focus();
      requestAnimationFrame(() => el.setSelectionRange(el.value.length, el.value.length));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [prefill?.nonce]);

  // 自适应高度（最多 8 行）
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 8 * 24)}px`;
  }, [text]);

  const submit = () => {
    const trimmed = text.trim();
    if (!trimmed || disabled) return;
    if (onSubmit(trimmed)) {
      setText('');
      setHistoryIndex(-1);
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    // 命令补全导航
    if (slashMatches.length > 0) {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setSlashIndex((i) => (i + 1) % slashMatches.length);
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        setSlashIndex((i) => (i - 1 + slashMatches.length) % slashMatches.length);
        return;
      }
      if (e.key === 'Tab') {
        e.preventDefault();
        // 补全后补空格：面板随条件渲染消失（见 onMouseDown 同款注释）
        setText(`${slashMatches[slashIndex].command} `);
        return;
      }
    }

    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      if (slashMatches.length > 0 && text !== slashMatches[slashIndex].command) {
        // 补全后补空格：面板随条件渲染消失（见 onMouseDown 同款注释）
        setText(`${slashMatches[slashIndex].command} `);
        return;
      }
      submit();
      return;
    }

    // 历史导航：仅在光标位于首行/末行且无补全时生效
    if (e.key === 'ArrowUp' && history.length > 0) {
      const el = e.currentTarget;
      if (el.value.slice(0, el.selectionStart).includes('\n')) return;
      e.preventDefault();
      const next = historyIndex === -1 ? history.length - 1 : Math.max(0, historyIndex - 1);
      if (historyIndex === -1) setDraftBeforeHistory(text);
      setHistoryIndex(next);
      setText(history[next]);
    } else if (e.key === 'ArrowDown' && historyIndex !== -1) {
      const el = e.currentTarget;
      if (el.value.slice(el.selectionEnd).includes('\n')) return;
      e.preventDefault();
      if (historyIndex >= history.length - 1) {
        setHistoryIndex(-1);
        setText(draftBeforeHistory);
      } else {
        setHistoryIndex(historyIndex + 1);
        setText(history[historyIndex + 1]);
      }
    }
  };

  // 按分组组织匹配命令（组序固定；组内无匹配项则跳过，避免空组头）
  const cmdGroups = CMD_GROUPS.map((g) => ({
    label: g.label,
    items: slashMatches.filter((c) => g.commands.includes(c.command)),
  })).filter((g) => g.items.length > 0);

  return (
    <div className="chat-input-area relative">
      {/* `/` 命令补全菜单：class 结构原样照搬「斜杠命令下拉框优化.html」，
          样式定义在同目录 inputCommand.css（原型 .cmd-* 原文）。 */}
      {slashMatches.length > 0 && (
        <div className="cmd-dropdown" role="listbox" aria-label="命令补全">
          <div className="cmd-header">
            <span className="cmd-title">可用命令</span>
            <span className="cmd-hint">
              <kbd>↑</kbd>
              <kbd>↓</kbd> 选择 <kbd>Enter</kbd> 确认
            </span>
          </div>
          <div className="cmd-list">
            {cmdGroups.map((g) => (
              <div key={g.label}>
                <div className="cmd-group">{g.label}</div>
                {g.items.map((c) => {
                  const meta = CMD_ICON[c.command] ?? CMD_ICON['/help'];
                  const Icon = meta.Icon;
                  // 活动项：与键盘导航 slashIndex 对应（按命令比对）
                  const active = slashMatches[slashIndex]?.command === c.command;
                  return (
                    <button
                      key={c.command}
                      type="button"
                      role="option"
                      aria-selected={active}
                      className={`cmd-item w-full text-left${active ? ' active' : ''}`}
                      onMouseEnter={() =>
                        setSlashIndex(slashMatches.findIndex((m) => m.command === c.command))
                      }
                      onMouseDown={(e) => {
                        e.preventDefault();
                        // 命令后补一个空格：含空格后 slashMatches 不再命中，
                        // 下拉框随条件渲染自动消失（与原型的 selectCmd 行为一致）
                        setText(`${c.command} `);
                        textareaRef.current?.focus();
                      }}
                    >
                      <span className={`cmd-ico ${meta.kind}`}>
                        <Icon size={15} />
                      </span>
                      <span className="cmd-info">
                        <span className="cmd-name">{c.command}</span>
                        <span className="cmd-desc">{c.description}</span>
                      </span>
                    </button>
                  );
                })}
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="chat-input-box">
        {/* 附件区：已上传文档等，位于输入文本上方 */}
        {topSlot}
        <textarea
          ref={textareaRef}
          value={text}
          onChange={(e) => setText(e.target.value.slice(0, MAX_INPUT_LENGTH))}
          onKeyDown={handleKeyDown}
          rows={1}
          disabled={disabled}
          placeholder={placeholder ?? (turnActive ? '轮次执行中…' : '输入消息，/ 查看命令')}
          aria-label="消息输入"
          className="chat-input-text disabled:opacity-60"
        />
        <div className="chat-input-bottom">
          <div className="chat-input-tools">{tools}</div>
          {turnActive ? (
            <button
              type="button"
              onClick={onInterrupt}
              aria-label="中断当前轮次"
              className="btn-send"
              style={{ background: 'var(--error, #dc2626)' }}
            >
              <CircleStop size={16} />
            </button>
          ) : (
            <button
              type="button"
              onClick={submit}
              disabled={disabled || !text.trim()}
              aria-label="发送"
              className="btn-send disabled:opacity-40"
            >
              <SendHorizontal size={16} />
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
