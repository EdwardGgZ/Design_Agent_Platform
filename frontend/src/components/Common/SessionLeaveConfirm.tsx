// 「确认中止会话」弹窗 —— UI 原样照搬「确认弹窗中止会话.html」。
// 触发场景：工作台中 live 会话未结束时的离开类操作（切换/新建/返回首页/个人空间）。
// ESC 与点击遮罩 = 取消；确认后由调用方执行原动作。

import { useEffect } from 'react';
import { createPortal } from 'react-dom';
import type { ReactNode } from 'react';
import './sessionLeaveConfirm.css';

export interface SessionLeaveConfirmProps {
  open: boolean;
  onCancel: () => void;
  onConfirm: () => void;
  /** 自定义正文（如「另一模块会话正在生成」）；缺省用「中止当前会话」默认文案。 */
  message?: ReactNode;
}

export function SessionLeaveConfirm({ open, onCancel, onConfirm, message }: SessionLeaveConfirmProps) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onCancel();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open, onCancel]);

  if (!open) return null;

  // Portal 渲染到 body：AppHeader 顶栏带 backdrop-filter（毛玻璃），
  // 会让内部 position:fixed 改为相对顶栏定位 —— 弹窗必须挂到 body
  // 才能正确覆盖全视口。
  return createPortal(
    <div
      className="slc-overlay"
      onClick={(e) => {
        if (e.target === e.currentTarget) onCancel();
      }}
    >
      <div className="slc-modal" role="dialog" aria-modal="true" aria-labelledby="slc-title">
        <div className="slc-header">
          <div className="slc-icon">
            {/* 警告三角（原型同款 SVG） */}
            <svg
              width="28"
              height="28"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" />
              <line x1="12" y1="9" x2="12" y2="13" />
              <line x1="12" y1="17" x2="12.01" y2="17" />
            </svg>
          </div>
          <div className="slc-title" id="slc-title">
            确认中止会话
          </div>
        </div>

        <div className="slc-body">
          {message ? (
            <p className="slc-desc">{message}</p>
          ) : (
            <p className="slc-desc">
              该操作会<span className="slc-highlight">中止当前会话</span>
              ，正在进行的任务将被中断，未保存的内容可能丢失。
              <br />
              是否继续该操作？
            </p>
          )}
          <div className="slc-warning">
            <span className="slc-warn-ico">
              <svg
                width="14"
                height="14"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <circle cx="12" cy="12" r="10" />
                <line x1="12" y1="8" x2="12" y2="12" />
                <line x1="12" y1="16" x2="12.01" y2="16" />
              </svg>
            </span>
            <span className="slc-warn-text">中止后无法恢复，当前对话记录和执行中的步骤将被终止。</span>
          </div>
        </div>

        <div className="slc-footer">
          <button type="button" className="slc-btn slc-btn-cancel" onClick={onCancel}>
            <svg
              width="15"
              height="15"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <line x1="18" y1="6" x2="6" y2="18" />
              <line x1="6" y1="6" x2="18" y2="18" />
            </svg>
            取消
          </button>
          <button type="button" className="slc-btn slc-btn-danger" onClick={onConfirm}>
            <svg
              width="15"
              height="15"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <polyline points="20 6 9 17 4 12" />
            </svg>
            继续中止
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
