import { create } from 'zustand';
import { useConversationStore } from './conversationStore';
import { useSessionStore } from './sessionStore';

export type TaskKind = 'generate' | 'edit';
export type TaskStatus = 'running' | 'completed' | 'failed' | 'interrupted';

export interface TaskItem {
  id: string;
  sid: string;
  sessionType: string;
  kind: TaskKind;
  title: string;
  turnIndex: number | null;
  status: TaskStatus;
  startedAt: number;
  finishedAt?: number;
  hasArtifact: boolean;
  error?: string;
  read: boolean;
}

interface FinishTaskInput {
  taskId?: string;
  turnIndex?: number | null;
  status: Exclude<TaskStatus, 'running'>;
  hasArtifact?: boolean;
  error?: string;
}

interface TaskState {
  tasks: TaskItem[];
  popupId: string | null;
  startTask: (sid: string) => string | null;
  finishTask: (sid: string, input: FinishTaskInput) => void;
  rejectTask: (sid: string, taskId?: string) => void;
  markRead: (id: string) => void;
  markAllRead: () => void;
  clearFinished: () => void;
  dismissPopup: () => void;
}

const MAX_TASKS = 30;
let taskSequence = 0;

function taskKind(sessionType: string): TaskKind {
  return sessionType.includes('edit') ? 'edit' : 'generate';
}

function compactTitle(value: string): string {
  const text = value.replace(/\s+/g, ' ').trim();
  return text.length > 24 ? `${text.slice(0, 24)}…` : text;
}

export const useTaskStore = create<TaskState>((set, get) => ({
  tasks: [],
  popupId: null,

  startTask: (sid) => {
    const existing = get().tasks.find((task) => task.sid === sid && task.status === 'running');
    if (existing) return existing.id;
    const session = useSessionStore.getState().sessions[sid];
    const conversation = useConversationStore.getState().conversations[sid];
    const latestUser = [...(conversation?.messages ?? [])]
      .reverse()
      .find((message) => message.kind === 'user');
    const sessionType = session?.session_type ?? '';
    const title = compactTitle(session?.title || (latestUser?.kind === 'user' ? latestUser.text : '') || '新任务');
    const task: TaskItem = {
      id: `${sid}:${latestUser?.createdAt ?? Date.now()}:${++taskSequence}`,
      sid,
      sessionType,
      kind: taskKind(sessionType),
      title,
      turnIndex: null,
      status: 'running',
      startedAt: Date.now(),
      hasArtifact: false,
      read: false,
    };
    set({ tasks: [task, ...get().tasks].slice(0, MAX_TASKS) });
    return task.id;
  },

  finishTask: (sid, input) => {
    const running = get().tasks.find(
      (task) =>
        task.sid === sid &&
        task.status === 'running' &&
        (!input.taskId || task.id === input.taskId),
    );
    if (!running) return;
    // 无产物的 completed 轮次（如模型受限中途停住）：直接移除进行中记录，
    // 不记入任务中心历史、不亮未读角标、不弹提醒浮层（仅在对话区提示）。
    if (input.status === 'completed' && !input.hasArtifact) {
      set({
        tasks: get().tasks.filter((item) => item.id !== running.id),
        popupId: get().popupId === running.id ? null : get().popupId,
      });
      return;
    }
    const task: TaskItem = {
      ...running,
      turnIndex: input.turnIndex ?? running.turnIndex,
      status: input.status,
      finishedAt: Date.now(),
      hasArtifact: input.hasArtifact ?? false,
      error: input.error,
      read: false,
    };
    set({
      tasks: [task, ...get().tasks.filter((item) => item.id !== running.id)],
      popupId: input.status === 'completed' && Boolean(input.hasArtifact) ? task.id : get().popupId,
    });
  },

  rejectTask: (sid, taskId) => {
    const running = get().tasks.find(
      (task) =>
        task.sid === sid &&
        task.status === 'running' &&
        (!taskId || task.id === taskId),
    );
    if (!running) return;
    const task: TaskItem = {
      ...running,
      status: 'interrupted',
      finishedAt: Date.now(),
      read: true,
    };
    set({ tasks: [task, ...get().tasks.filter((item) => item.id !== running.id)] });
  },

  markRead: (id) => {
    set({
      tasks: get().tasks.map((task) => (task.id === id ? { ...task, read: true } : task)),
      popupId: get().popupId === id ? null : get().popupId,
    });
  },

  markAllRead: () => {
    set({
      tasks: get().tasks.map((task) =>
        task.status === 'running' ? task : { ...task, read: true },
      ),
      popupId: null,
    });
  },

  clearFinished: () => {
    const tasks = get().tasks.filter((task) => task.status === 'running');
    const popupId = tasks.some((task) => task.id === get().popupId) ? get().popupId : null;
    set({ tasks, popupId });
  },

  dismissPopup: () => set({ popupId: null }),
}));

export function isTaskRunning(taskId: string): boolean {
  return useTaskStore
    .getState()
    .tasks.some((task) => task.id === taskId && task.status === 'running');
}

let watcherStarted = false;

export function startTaskWatcher(): void {
  if (watcherStarted) return;
  watcherStarted = true;
  useConversationStore.subscribe((state, previous) => {
    for (const [sid, conversation] of Object.entries(state.conversations)) {
      const wasActive = previous.conversations[sid]?.turnActive ?? false;
      if (!wasActive || conversation.turnActive) continue;
      useTaskStore.getState().finishTask(sid, { status: 'interrupted' });
    }
  });
}
