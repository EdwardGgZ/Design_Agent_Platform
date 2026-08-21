// 会话 REST API：创建 / 查询 / 关闭 / REST 兜底轮次提交 / 产物下载。

import { api } from './client';
import { API_BASE_PATH } from '../utils/constants';
import { useAuthStore } from '../store/authStore';
import type { ModelTypeInfo, SkillTypeInfo } from '../types/session';
import type {
  DeleteResponse,
  SavedArtifact,
  SavedArtifactListResponse,
  SessionCreateRequest,
  SessionListResponse,
  SessionResponse,
  SiteStats,
  TurnListResponse,
  TurnResponse,
  UploadDocResponse,
  UserStats,
  WorkspaceFileListResponse,
} from '../types/api';

export async function createSession(body: SessionCreateRequest): Promise<SessionResponse> {
  return api.post(`${API_BASE_PATH}/v1/sessions`, { json: body }).json<SessionResponse>();
}

/** 获取可用技能类型列表（GET /v1/sessions/skill-types，供前端选择器使用）。 */
export async function listSkillTypes(): Promise<SkillTypeInfo[]> {
  return api.get(`${API_BASE_PATH}/v1/sessions/skill-types`).json<SkillTypeInfo[]>();
}

/** 获取可选模型列表（GET /v1/sessions/model-types，后端读 MODELS 注册表）。 */
export async function listModelTypes(): Promise<ModelTypeInfo[]> {
  return api.get(`${API_BASE_PATH}/v1/sessions/model-types`).json<ModelTypeInfo[]>();
}

/** 服务端权威会话列表（§2.6，limit/offset 分页，按 created_at 倒序；可按 session_type 过滤）。 */
export async function listSessions(params?: {
  limit?: number;
  offset?: number;
  session_type?: string;
}): Promise<SessionListResponse> {
  const searchParams = new URLSearchParams();
  if (params?.limit !== undefined) searchParams.set('limit', String(params.limit));
  if (params?.offset !== undefined) searchParams.set('offset', String(params.offset));
  if (params?.session_type) searchParams.set('session_type', params.session_type);
  return api.get(`${API_BASE_PATH}/v1/sessions`, { searchParams }).json<SessionListResponse>();
}

export async function getSession(sid: string): Promise<SessionResponse> {
  return api.get(`${API_BASE_PATH}/v1/sessions/${sid}`).json<SessionResponse>();
}

/** 轮次历史（§2.7，按 turn_index 升序，after_index 游标分页）。 */
export async function listTurns(
  sid: string,
  params?: { after_index?: number; limit?: number },
): Promise<TurnListResponse> {
  const searchParams = new URLSearchParams();
  if (params?.after_index !== undefined) searchParams.set('after_index', String(params.after_index));
  if (params?.limit !== undefined) searchParams.set('limit', String(params.limit));
  return api.get(`${API_BASE_PATH}/v1/sessions/${sid}/turns`, { searchParams }).json<TurnListResponse>();
}

export async function closeSession(sid: string): Promise<DeleteResponse> {
  return api.delete(`${API_BASE_PATH}/v1/sessions/${sid}`).json<DeleteResponse>();
}

/** Activate a COLD session — load from MinIO + assign warm pool container. */
export async function activateSession(sid: string): Promise<SessionResponse> {
  return api.post(`${API_BASE_PATH}/v1/sessions/${sid}/activate`).json<SessionResponse>();
}

/** Deactivate a LIVE session — save to MinIO + release container. */
export async function deactivateSession(
  sid: string,
): Promise<{ session_id: string; status: string }> {
  return api
    .post(`${API_BASE_PATH}/v1/sessions/${sid}/deactivate`)
    .json<{ session_id: string; status: string }>();
}

/** Get session archive metadata from MinIO (turns count, archive date, etc.). */
export async function getSessionMinioHistory(sid: string): Promise<Record<string, unknown>> {
  return api.get(`${API_BASE_PATH}/v1/sessions/${sid}/minio-history`).json<Record<string, unknown>>();
}

/** List all archived sessions for the current tenant directly from MinIO. */
export async function listMinioSessions(): Promise<Record<string, unknown>[]> {
  return api.get(`${API_BASE_PATH}/v1/sessions/minio-sessions`).json<Record<string, unknown>[]>();
}

/** 工作区文件列表（§2.8，page_token 游标分页 + prefix 前缀过滤，F5.2）。 */
export async function listWorkspaceFiles(
  sid: string,
  params?: { limit?: number; page_token?: string; prefix?: string },
): Promise<WorkspaceFileListResponse> {
  const searchParams = new URLSearchParams();
  if (params?.limit !== undefined) searchParams.set('limit', String(params.limit));
  if (params?.page_token) searchParams.set('page_token', params.page_token);
  if (params?.prefix) searchParams.set('prefix', params.prefix);
  return api
    .get(`${API_BASE_PATH}/v1/sessions/${sid}/workspace/files`, { searchParams })
    .json<WorkspaceFileListResponse>();
}

/**
 * 工作区单文件下载直链（F5.4）：path 逐段 encode、
 * 保留 / 分隔；<a download> 导航由浏览器跟随后端 presigned 302。
 * API Key 认证已移除——不再需要 ?api_key= 查询参数。
 */
export function workspaceFileUrl(sid: string, path: string): string {
  const encodedPath = path.split('/').map(encodeURIComponent).join('/');
  return `${API_BASE_PATH}/v1/sessions/${sid}/workspace/files/${encodedPath}`;
}

/** 上传需求说明文档（pdf/docx/pptx/html）：后端保存源文件，Agent 在对话中调用 read-document 技能解析。 */
export async function uploadSessionFile(sid: string, file: File): Promise<UploadDocResponse> {
  const form = new FormData();
  form.append('file', file);
  return api
    .post(`${API_BASE_PATH}/v1/sessions/${sid}/files`, { body: form })
    .json<UploadDocResponse>();
}

/** 删除已上传的需求说明文档（源文件与解析出的 markdown 一并清理）。 */
export async function deleteSessionFile(sid: string, filename: string): Promise<void> {
  const searchParams = new URLSearchParams({ filename });
  await api.delete(`${API_BASE_PATH}/v1/sessions/${sid}/files`, { searchParams });
}

/** REST 兜底提交轮次（WS 不可用时，阻塞直到轮次完成）。files 为已上传需求文档路径列表。 */
export async function submitTurnRest(
  sid: string,
  text: string,
  permissionMode?: string,
  files?: string[],
): Promise<TurnResponse> {
  return api
    .post(`${API_BASE_PATH}/v1/sessions/${sid}/turns`, {
      json: {
        text,
        ...(permissionMode ? { permission_mode: permissionMode } : {}),
        ...(files && files.length > 0 ? { files } : {}),
      },
      timeout: false,
    })
    .json<TurnResponse>();
}

/**
 * 产物下载 URL（API Key 认证已移除）：
 * <video>/<a> 无法携带自定义头，浏览器直接导航跟随 S3 302 重定向。
 * 身份经 ?user_login= 传递（后端 deps.py 对无头请求的回退，同 WS 模式）。
 */
export function artifactUrl(sid: string, turnIndex: number): string {
  const login = useAuthStore.getState().guipUser?.loginName || 'local-dev';
  return `${API_BASE_PATH}/v1/sessions/${sid}/turns/${turnIndex}/artifact?user_login=${encodeURIComponent(login)}`;
}

/** 视频内嵌播放 URL（mode=stream 走服务端流式，避免 302 CORS，支持 Range）。 */
export function artifactStreamUrl(sid: string, turnIndex: number): string {
  return `${artifactUrl(sid, turnIndex)}&mode=stream`;
}

/** 产物源码 URL（mode=source 返回文本；html 类产物供「源码」tab 展示）。 */
export function artifactSourceUrl(sid: string, turnIndex: number): string {
  return `${artifactUrl(sid, turnIndex)}&mode=source`;
}

/**
 * 触发浏览器下载产物：<a download> 直链由浏览器流式落盘
 *（不再 fetch→blob 全量内存缓冲；A2/C1）。
 */
export function downloadArtifact(sid: string, turnIndex: number, filename?: string): void {
  const a = document.createElement('a');
  a.href = artifactUrl(sid, turnIndex);
  a.download = filename || `${sid}_${turnIndex}.mp4`;
  document.body.appendChild(a);
  a.click();
  a.remove();
}

// ── 个人空间：作品收藏与任务统计 ────────────────────────────────────

/** 收藏作品到个人空间（幂等）。 */
export async function saveArtifact(artifactId: string): Promise<SavedArtifact> {
  return api.post(`${API_BASE_PATH}/v1/artifacts/${artifactId}/save`).json<SavedArtifact>();
}

/** 取消收藏。 */
export async function unsaveArtifact(artifactId: string): Promise<void> {
  await api.delete(`${API_BASE_PATH}/v1/artifacts/${artifactId}/save`);
}

/** 当前用户个人空间列表（分页，可按 kind 过滤）。 */
export async function listSavedArtifacts(params?: {
  limit?: number;
  offset?: number;
  kind?: string;
}): Promise<SavedArtifactListResponse> {
  const searchParams = new URLSearchParams();
  if (params?.limit !== undefined) searchParams.set('limit', String(params.limit));
  if (params?.offset !== undefined) searchParams.set('offset', String(params.offset));
  if (params?.kind) searchParams.set('kind', params.kind);
  const qs = searchParams.toString();
  return api
    .get(`${API_BASE_PATH}/v1/users/me/saved-artifacts${qs ? `?${qs}` : ''}`)
    .json<SavedArtifactListResponse>();
}

/** 任务统计：完成数（作品数）与收藏数。 */
export async function getUserStats(): Promise<UserStats> {
  return api.get(`${API_BASE_PATH}/v1/users/me/stats`).json<UserStats>();
}

/** 全站统计（管理员视角）：所有用户作品数 / 收藏数聚合，不依赖任务表。 */
export async function getSiteStats(): Promise<SiteStats> {
  return api.get(`${API_BASE_PATH}/v1/stats/all`).json<SiteStats>();
}
