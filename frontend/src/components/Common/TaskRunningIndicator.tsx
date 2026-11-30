import { useEffect, useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import { startGeneratingWatcher, useGeneratingStore } from '../../store/generatingStore';
import { startTaskWatcher, useTaskStore } from '../../store/taskStore';
import { TaskMascot } from './TaskMascot';
import { openTask, remoteTask } from './taskShared';

/** 进行中文案（固定短语，按字拆开做波峰）。 */
const RUNNING_TEXT = '生成任务正在进行';
/** 相邻两个字的动画延迟差：整行读起来就是一道浪从左扫到右。 */
const WAVE_STEP_MS = 55;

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
      {/* 逐字包 span 才能让波峰依次扫过；整句用 aria-label 交给读屏，
          每个字置 aria-hidden，避免被逐字念出来。 */}
      <span className="task-running-text" aria-label={RUNNING_TEXT}>
        {Array.from(RUNNING_TEXT).map((char, index) => (
          <span
            key={`${char}-${index}`}
            className="task-running-char"
            style={{ animationDelay: `${index * WAVE_STEP_MS}ms` }}
            aria-hidden="true"
          >
            {char}
          </span>
        ))}
      </span>
    </button>
  );
}
