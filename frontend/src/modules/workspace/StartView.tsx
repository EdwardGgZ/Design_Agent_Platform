// 初始「开始会话」页（通用工作台）：进入模块未选中会话时的引导态。
// 设计：能力域 hero（图标/标题/描述）+ 示例提示词 chips（点击填充）+ 主输入框
//（首条消息即自动创建会话）+「手动创建会话」入口。
// 模型与执行策略选择与输入栏统一（ppt_agent 风格紧凑下拉）。

import { Loader2, SendHorizontal, Sparkles } from 'lucide-react';
import { useState } from 'react';
import type { ReactNode } from 'react';
import type { AgentDescriptor } from '../../platform/types';
import { moduleIconFor } from '../../shared/moduleIcon';
import { ModelSelector } from './ModelSelector';
import { DocChip, UploadButton } from './DocChips';
import { PolicySelector } from '../../components/Chat/PolicySelector';
import { useUiStore } from '../../store/uiStore';
import { GENERATION_MODE_LABELS, type GenerationMode } from '../../types/session';
import './startView.css';

export interface StartViewProps {
  /** 当前能力域描述符（hero 文案与示例提示词来源）。 */
  agent: AgentDescriptor;
  /** 创建会话进行中（禁用输入避免重复提交）。 */
  disabled: boolean;
  /** 输入首条消息即建会话：将文本上抛，由模块页创建会话后立即提交。 */
  onFirstMessage: (text: string) => void;
  /** 是否展示「上传文档」（按能力域 capabilities.upload）。 */
  showUpload?: boolean;
  /** 建会话前暂存的需求文档（无 sid，待会话创建后统一上传）。 */
  pendingFiles?: File[];
  onPickFile?: (file: File) => void;
  onRemovePendingFile?: (index: number) => void;
  /** 起始页底部（输入框与示例下方）展示的提示横幅。 */
  banner?: ReactNode;
}

export function StartView({
  agent,
  disabled,
  onFirstMessage,
  showUpload = false,
  pendingFiles = [],
  onPickFile,
  onRemovePendingFile,
  banner,
}: StartViewProps) {
  const [text, setText] = useState('');
  const generationMode = useUiStore((s) => s.generationMode);
  const setGenerationMode = useUiStore((s) => s.setGenerationMode);
  const showGenerationMode = agent.sessionType === 'design-taste-frontend';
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

      {showGenerationMode && (
        <div className="generation-mode-row" role="group" aria-label="原型生成模式">
          <span className="generation-mode-label">生成模式</span>
          <div className="generation-mode-options">
            {(['default', 'pc', 'mobile'] as const).map((mode: GenerationMode) => (
              <button
                key={mode}
                type="button"
                className={`generation-mode-option${generationMode === mode ? ' active' : ''}`}
                aria-pressed={generationMode === mode}
                disabled={disabled}
                onClick={() => setGenerationMode(mode)}
              >
                {GENERATION_MODE_LABELS[mode]}
              </button>
            ))}
          </div>
        </div>
      )}

      <form
        className="chat-input empty-composer"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        {/* 暂存的需求文档（无会话时先本地展示，建会话后自动上传） */}
        {pendingFiles.length > 0 && (
          <div className="start-pending-docs" role="list" aria-label="待上传需求文件">
            <style>{`@keyframes oh-chip-in{from{opacity:0;transform:translateY(-6px) scale(.96)}to{opacity:1;transform:translateY(0) scale(1)}}`}</style>
            {pendingFiles.map((file, i) => (
              <DocChip
                key={`${file.name}-${i}`}
                filename={file.name}
                size={file.size}
                disabled={disabled}
                onDelete={() => onRemovePendingFile?.(i)}
              />
            ))}
          </div>
        )}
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
          {/* 工具组靠左（模型 / 执行策略 / 上传文档），发送按钮靠右 ——
              与历史会话输入栏（chat-input-bottom）的排布保持一致 */}
          <div className="composer-tools">
            <ModelSelector disabled={disabled} />
            <PolicySelector disabled={disabled} />
            {showUpload && (
              <UploadButton onPickFile={onPickFile} disabled={disabled} />
            )}
          </div>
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

      {/* 固定免责提示：新建页没有消息流，同样常驻在输入框正下方 */}
      <p className="ai-disclaimer">内容由AI生成，请在核实后进行使用</p>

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

      {banner}

    </div>
  );
}
