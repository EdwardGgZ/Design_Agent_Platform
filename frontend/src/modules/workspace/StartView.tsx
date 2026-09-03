// 初始「开始会话」页（通用工作台）：进入模块未选中会话时的引导态。
// 设计：能力域 hero（图标/标题/描述）+ 示例提示词 chips（点击填充）+ 主输入框
//（首条消息即自动创建会话）+「手动创建会话」入口。
// 模型与执行策略选择与输入栏统一（ppt_agent 风格紧凑下拉）。

import { Loader2, SendHorizontal, Sparkles } from 'lucide-react';
import { useState } from 'react';
import type { AgentDescriptor } from '../../platform/types';
import { moduleIconFor } from '../../shared/moduleIcon';
import { ModelSelector } from './ModelSelector';
import { PolicySelector } from '../../components/Chat/PolicySelector';
import './startView.css';

export interface StartViewProps {
  /** 当前能力域描述符（hero 文案与示例提示词来源）。 */
  agent: AgentDescriptor;
  /** 创建会话进行中（禁用输入避免重复提交）。 */
  disabled: boolean;
  /** 输入首条消息即建会话：将文本上抛，由模块页创建会话后立即提交。 */
  onFirstMessage: (text: string) => void;
}

export function StartView({ agent, disabled, onFirstMessage }: StartViewProps) {
  const [text, setText] = useState('');
  const HeroIcon = moduleIconFor(agent.id);

  const submit = () => {
    const value = text.trim();
    if (!value || disabled) return;
    onFirstMessage(value);
    setText('');
  };

  const fillExample = (example: string) => {
    if (disabled) return;
    setText(example);
  };

  return (
    <div className="start-view">
      <div className="start-hero">
        <div className={`start-hero-icon ${agent.theme.iconClass}`}>
          <HeroIcon />
        </div>
        <h2 className="start-title">{agent.title}</h2>
        <p className="start-subtitle">{agent.subtitle}</p>
        <p className="start-desc">{agent.description}</p>
      </div>

      {/* <div className="start-options">
        <div className="start-option-item">
          <span className="start-option-label">模型</span>
          <ModelSelector disabled={disabled} />
        </div>
        <span className="start-option-divider" />
        <div className="start-option-item">
          <span className="start-option-label">执行策略</span>
          <PolicySelector disabled={disabled} />
        </div>
      </div> */}

      <form
        className="chat-input empty-composer"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <textarea
          className="chat-textarea"
          value={text}
          disabled={disabled}
          placeholder={`描述您的需求，开始${agent.title}创作…`}
          rows={3}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              submit();
            }
          }}
        />
        <div className="composer-toolbar">
          <ModelSelector disabled={disabled} />
          <PolicySelector disabled={disabled} />
          <button
            type="submit"
            className="btn-send"
            disabled={disabled || !text.trim()}
            aria-label="发送"
          >
            {disabled ? <Loader2 size={16} className="spin" /> : <SendHorizontal size={16} />}
          </button>
        </div>
      </form>

      {agent.examples && agent.examples.length > 0 && (
        <div className="start-examples" style={{ marginTop: 4 }}>
          <span className="start-examples-label">
            <Sparkles size={13} />
            试试这样开始：
          </span>
          <div className="start-examples-chips">
            {agent.examples.map((example) => (
              <button
                key={example}
                type="button"
                className="start-example-chip"
                disabled={disabled}
                onClick={() => fillExample(example)}
              >
                {example}
              </button>
            ))}
          </div>
        </div>
      )}

    </div>
  );
}
