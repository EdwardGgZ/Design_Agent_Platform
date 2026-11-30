import { createPortal } from 'react-dom';
import { useNavigate } from 'react-router-dom';
import { X } from 'lucide-react';
import { useTaskStore } from '../../store/taskStore';
import { openTask } from './taskShared';
import { TaskMascot } from './TaskMascot';

export function TaskReminder() {
  const navigate = useNavigate();
  const dismissPopup = useTaskStore((state) => state.dismissPopup);
  const popup = useTaskStore(
    (state) => state.tasks.find((task) => task.id === state.popupId && task.status === 'completed') ?? null,
  );

  // 不设自动过期：提醒一直挂在页面上，只有用户点「×」或点气泡跳转时才消失。
  // 下一轮生成完成会用新的 popupId 覆盖内容，因此不会堆叠。
  if (!popup) return null;

  return createPortal(
    <div className="task-reminder-layer">
      <div className="task-reminder task-reminder--popup" role="status">
        <TaskMascot className="task-reminder-mascot" />
        <div className="task-reminder-bubble">
          <button
            type="button"
            className="task-reminder-body"
            onClick={() => openTask(popup, navigate, dismissPopup)}
          >
            <span className="task-reminder-copy">
              <strong>生成完成</strong>
              <span>{popup.hasArtifact ? '内容已经准备好，点击查看产物' : '内容已经准备好，点击查看对话'}</span>
            </span>
          </button>
          <button
            type="button"
            className="task-reminder-close"
            aria-label="关闭提醒"
            title="关闭提醒"
            onClick={dismissPopup}
          >
            <X size={17} aria-hidden="true" />
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
