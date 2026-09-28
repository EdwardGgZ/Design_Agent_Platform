// 重命名会话输入对话框：ModalShell（焦点圈定 / Escape 取消）+ 受控输入框。
//
// 现有弹窗原语只有「确认 / 取消」（ConfirmDialog），重命名需要文本输入，
// 故按同一形态扩展本组件：容器与输入框样式私有（renameSessionDialog.css），
// 标题 / 说明 / 按钮组复用 confirmDialog.css 的既有规则（组件内显式导入，
// 不依赖其它组件的副作用导入）。
//
// 交互约定：
// - 打开时用当前标题重置输入并聚焦全选；
// - Enter 提交、Escape / 遮罩外不关闭（与 ConfirmDialog 一致，避免误丢输入）；
// - 标题去空白后为空或与打开时完全相同 → 主按钮禁用（无意义提交不发请求）。

import { useEffect, useRef, useState } from 'react';
import { ModalShell } from '../../components/Common/ModalShell';
import { SESSION_TITLE_MAX_LEN } from '../../hooks/useRenameSession';
import '../../components/Common/confirmDialog.css';
import './renameSessionDialog.css';

export interface RenameSessionDialogProps {
  open: boolean;
  /** 当前标题（会话持久化的自定义标题；null 表示尚未重命名 → 空串显示）。 */
  initialTitle: string;
  onConfirm: (title: string) => void;
  onCancel: () => void;
}

export function RenameSessionDialog({
  open,
  initialTitle,
  onConfirm,
  onCancel,
}: RenameSessionDialogProps) {
  const [value, setValue] = useState(initialTitle);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    setValue(initialTitle);
    // 延迟到渲染提交后聚焦：ModalShell 打开瞬间才挂载 DOM，立即 focus 会落空。
    const timer = window.setTimeout(() => {
      inputRef.current?.focus();
      inputRef.current?.select();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [open, initialTitle]);

  const trimmed = value.trim();
  const canSubmit = trimmed.length > 0 && trimmed !== initialTitle.trim();

  const submit = () => {
    if (!canSubmit) return;
    onConfirm(trimmed);
  };

  return (
    <ModalShell
      open={open}
      onClose={onCancel}
      ariaLabel="重命名会话"
      maxWidthClass="max-w-md"
      closeOnOverlayClick={false}
      dataTestId="rename-session-dialog"
    >
      <h2 className="confirm-dialog-title">重命名会话</h2>
      <p className="confirm-dialog-message">
        仅修改列表与对话区显示的标题，不影响对话内容与已生成的产物。
      </p>
      <input
        ref={inputRef}
        type="text"
        className="rename-session-input"
        value={value}
        maxLength={SESSION_TITLE_MAX_LEN}
        placeholder="请输入会话标题"
        aria-label="会话标题"
        onChange={(e) => setValue(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') {
            e.preventDefault();
            submit();
          }
        }}
      />
      <div className="confirm-dialog-actions">
        <button type="button" onClick={onCancel} className="confirm-dialog-cancel-btn">
          取消
        </button>
        <button
          type="button"
          onClick={submit}
          disabled={!canSubmit}
          className="confirm-dialog-confirm-btn"
        >
          保存
        </button>
      </div>
    </ModalShell>
  );
}
