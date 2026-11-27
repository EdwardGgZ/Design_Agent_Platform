import { useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { AlertCircle, CheckCircle2, ListTodo, LoaderCircle } from 'lucide-react';
import { formatNoticeTime } from '../../config/announcements';
import { startTaskWatcher, useTaskStore, type TaskItem } from '../../store/taskStore';
import { KIND_LABEL, STATUS_LABEL, openTask, taskName } from './taskShared';
import './taskCenter.css';

function TaskRow({ task, onOpen }: { task: TaskItem; onOpen: () => void }) {
  const at = task.finishedAt ?? task.startedAt;
  return (
    <button
      type="button"
      className={`task-row task-row--${task.status}${!task.read ? ' is-unread' : ''}`}
      onClick={onOpen}
    >
      <span className="task-row-icon">
        {task.status === 'completed' ? (
          <CheckCircle2 size={19} aria-hidden="true" />
        ) : task.status === 'failed' ? (
          <AlertCircle size={19} aria-hidden="true" />
        ) : (
          <LoaderCircle size={18} aria-hidden="true" />
        )}
      </span>
      <span className="task-row-content">
        <span className="task-row-title">
          {KIND_LABEL[task.kind]}「{taskName(task.title)}」
        </span>
        <span className="task-row-meta">
          {STATUS_LABEL[task.status]}
          {at > 0 ? ` · ${formatNoticeTime(new Date(at).toISOString())}` : ''}
        </span>
      </span>
      {!task.read ? <span className="task-row-unread" /> : null}
    </button>
  );
}

export function TaskCenter({ variant = 'header' }: { variant?: 'header' | 'nav' }) {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const tasks = useTaskStore((state) => state.tasks);
  const markAllRead = useTaskStore((state) => state.markAllRead);
  const clearFinished = useTaskStore((state) => state.clearFinished);

  useEffect(() => {
    startTaskWatcher();
  }, []);

  useEffect(() => setOpen(false), [pathname]);

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  const finished = useMemo(
    () => tasks.filter((task) => task.status !== 'running'),
    [tasks],
  );
  const unread = finished.filter((task) => !task.read).length;

  return (
    <div className={`task-center${variant === 'nav' ? ' task-center--nav' : ''}`} ref={rootRef}>
      <button
        type="button"
        className={`task-center-btn${variant === 'nav' ? ' task-center-btn--nav' : ''}${
          open ? ' is-open' : ''
        }`}
        aria-expanded={open}
        aria-haspopup="dialog"
        title="查看历史任务"
        onClick={() => setOpen((value) => !value)}
      >
        任务中心
        {unread > 0 ? (
          <span className="task-center-badge">{unread > 99 ? '99+' : unread}</span>
        ) : null}
      </button>

      {open && (
        <div className="task-panel" role="dialog" aria-label="任务中心">
          <div className="task-panel-head">
            <div>
              <strong>任务中心</strong>
              <span>{finished.length > 0 ? `${finished.length} 条历史记录` : '任务完成后会记录在这里'}</span>
            </div>
            <ListTodo size={20} aria-hidden="true" />
          </div>

          <div className="task-panel-list">
            {finished.length === 0 ? (
              <div className="task-panel-empty">
                <ListTodo size={28} aria-hidden="true" />
                <span>暂无历史任务</span>
                <small>发起生成或编辑后，完成记录会出现在这里</small>
              </div>
            ) : (
              <section className="task-group">
                {finished.map((task) => (
                  <TaskRow
                    key={task.id}
                    task={task}
                    onOpen={() => openTask(task, navigate, () => setOpen(false))}
                  />
                ))}
              </section>
            )}
          </div>

          <div className="task-panel-actions">
            <button type="button" onClick={clearFinished} disabled={finished.length === 0}>
              清除记录
            </button>
            <button type="button" onClick={markAllRead} disabled={unread === 0}>
              全部已读
            </button>
          </div>
        </div>
      )}
    </div>
  );
}