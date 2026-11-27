import type { NavigateFunction } from 'react-router-dom';
import type { SessionOccupant } from '../../api/sessions';
import { getAgentBySessionType } from '../../platform/registry';
import { useSessionStore } from '../../store/sessionStore';
import { useTaskStore, type TaskItem, type TaskKind } from '../../store/taskStore';
import { useUiStore } from '../../store/uiStore';

export const KIND_LABEL: Record<TaskKind, string> = {
  generate: '生成',
  edit: '编辑',
};

export const STATUS_LABEL: Record<TaskItem['status'], string> = {
  running: '进行中',
  completed: '已完成',
  failed: '异常结束',
  interrupted: '已中断',
};

export function taskName(title: string): string {
  return title.replace(/任务$/, '').trim() || title;
}

export function remoteTask(item: SessionOccupant): TaskItem {
  return {
    id: `remote:${item.session_id}`,
    sid: item.session_id,
    sessionType: item.session_type,
    kind: item.session_type.includes('edit') ? 'edit' : 'generate',
    title: item.title || '新任务',
    turnIndex: null,
    status: 'running',
    startedAt: 0,
    hasArtifact: false,
    read: false,
  };
}

export function openTask(task: TaskItem, navigate: NavigateFunction, close: () => void): void {
  close();
  const agent = getAgentBySessionType(task.sessionType);
  if (!agent) return;
  if (task.status !== 'running') useTaskStore.getState().markRead(task.id);
  useSessionStore.getState().selectSession(task.sid);
  if (task.hasArtifact) useUiStore.getState().requestArtifactOpen(task.sid);
  navigate(`${agent.route}/${task.sid}`);
}