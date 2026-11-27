import { useEffect } from 'react';
import { createPortal } from 'react-dom';
import { useNavigate } from 'react-router-dom';
import { X } from 'lucide-react';
import { useTaskStore } from '../../store/taskStore';
import { openTask } from './taskShared';
import { TaskMascot } from './TaskMascot';

const POPUP_MS = 8000;

export function TaskReminder() {
  const navigate = useNavigate();
  const dismissPopup = useTaskStore((state) => state.dismissPopup);
  const popup = useTaskStore(
    (state) => state.tasks.find((task) => task.id === state.popupId && task.status === 'completed') ?? null,
  );

  useEffect(() => {
    if (!popup) return;
    const timer = window.setTimeout(dismissPopup, POPUP_MS);
    return () => window.clearTimeout(timer);
  }, [popup, dismissPopup]);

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
            aria-label="忽略本次提醒"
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
