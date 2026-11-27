import { useEffect, useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import { startGeneratingWatcher, useGeneratingStore } from '../../store/generatingStore';
import { startTaskWatcher, useTaskStore } from '../../store/taskStore';
import { TaskMascot } from './TaskMascot';
import { openTask, remoteTask } from './taskShared';

export function TaskRunningIndicator() {
  const navigate = useNavigate();
  const tasks = useTaskStore((state) => state.tasks);
  const remote = useGeneratingStore((state) => state.items);

  useEffect(() => {
    startTaskWatcher();
    startGeneratingWatcher();
  }, []);

  const running = useMemo(() => {
    const local = tasks.filter((task) => task.status === 'running');
    const localIds = new Set(local.map((task) => task.sid));
    return [...local, ...remote.filter((item) => !localIds.has(item.session_id)).map(remoteTask)];
  }, [tasks, remote]);

  const task = running[0];
  if (!task) return null;

  return (
    <button
      type="button"
      className="task-running"
      title="生成任务正在进行，点击查看"
      aria-label="生成任务正在进行，点击查看"
      onClick={() => openTask(task, navigate, () => {})}
    >
      <TaskMascot />
      <span className="task-running-text">生成任务正在进行</span>
    </button>
  );
}
