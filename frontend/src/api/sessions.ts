// 会话 REST API：创建 / 查询 / 关闭 / REST 兜底轮次提交 / 产物下载。

import { api } from './client';
import { API_BASE_PATH } from '../utils/constants';
import { useAuthStore } from '../store/authStore';
import type { ModelTypeInfo, SkillTypeInfo } from '../types/session';
import type {
  ArtifactCounts,
  DeleteResponse,
  SavedArtifact,
  SavedArtifactListResponse,
  SessionCreateRequest,
  SessionListResponse,
  SessionRenameRequest,
  SessionResponse,
  SiteStats,
  TurnListResponse,
  TurnResponse,
  UploadDocResponse,
  UserStats,
} from '../types/api';

/**
 * 组装查询参数：必须返回普通对象，不能返回 URLSearchParams。
 *
 * ky 判断「有没有查询参数」用的是 `searchParams.size > 0`（ky 内部
 * hasSearchParameters）。URLSearchParams.size 是 Chrome 113 才引入的属性，
 * 内网客户端内核为 Chromium 108，读出来是 undefined，于是被判定为「无参数」，
 * 整段查询串被静默丢弃——表现为请求 URL 上完全没有任何 `?` 参数
 * （后端收到后报查询参数 missing，例如删除文件 422）。
 *
 * 普通对象走 ky 的 `Object.keys().length > 0` 分支，任何内核都支持。
 */
function queryOf(entries: Record<string, string | number | undefined>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(entries)) {
    if (value === undefined || value === '') continue;
    out[key] = String(value);
  }
  return out;
}

export async function createSession(
  body: SessionCreateRequest,
  opts: { force?: boolean } = {},
): Promise<SessionResponse> {
  return api
    .post(`${API_BASE_PATH}/v1/sessions`, {
      json: body,
      searchParams: opts.force ? { force: 'true' } : undefined,
    })
    .json<SessionResponse>();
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
  return api
    .get(`${API_BASE_PATH}/v1/sessions`, {
      searchParams: queryOf({
        limit: params?.limit,
        offset: params?.offset,
        session_type: params?.session_type,
      }),
    })
    .json<SessionListResponse>();
}

export async function getSession(sid: string): Promise<SessionResponse> {
  return api.get(`${API_BASE_PATH}/v1/sessions/${sid}`).json<SessionResponse>();
}

/** 并发占用预检结果：本登录名下正占用全局槽位的「正在生成」会话（跨模块）。 */
export interface SessionOccupant {
  session_id: string;
  session_type: string;
  title: string | null;
}

/**
 * 切换/新建前的并发占用预检（GET /v1/sessions/occupant）。
 *
 * 并发按 login_name 全局计（跨模块），本模块列表看不到其他模块的占用者，
 * 故由后端权威返回「本登录名下正在生成的会话」及其模块。``excludeSid`` 传切换
 * 目标（正被别处生成的目标会话不算占用者）。预检失败由调用方容错（不阻断切换）。
 */
export async function getBusyOccupant(excludeSid?: string): Promise<SessionOccupant | null> {
  const resp = await api
    .get(`${API_BASE_PATH}/v1/sessions/occupant`, {
      searchParams: queryOf({ exclude: excludeSid }),
    })
    .json<{ occupant: SessionOccupant | null }>();
  return resp.occupant;
}

/**
 * 本登录名下「正在生成」的会话（GET /v1/sessions/generating）。
 *
 * 通知中心的呼吸红点靠它跨页签 / 跨设备：另一个页签（或另一台设备）用同一
 * 登录名发起轮次时，本页签也能看到「有对话在跑」。数据源是后端 live 会话而非
 * 库里的 ``running`` 行，进程崩溃不会留下永不消失的红点。
 */
export async function listGeneratingSessions(): Promise<SessionOccupant[]> {
  const resp = await api
    .get(`${API_BASE_PATH}/v1/sessions/generating`)
    .json<{ items: SessionOccupant[] }>();
  return resp.items;
}

/** 轮次历史（§2.7，按 turn_index 升序，after_index 游标分页）。 */
export async function listTurns(
  sid: string,
  params?: { after_index?: number; limit?: number },
): Promise<TurnListResponse> {
  return api
    .get(`${API_BASE_PATH}/v1/sessions/${sid}/turns`, {
      searchParams: queryOf({ after_index: params?.after_index, limit: params?.limit }),
    })
    .json<TurnListResponse>();
}

export async function closeSession(sid: string): Promise<DeleteResponse> {
  return api.delete(`${API_BASE_PATH}/v1/sessions/${sid}`).json<DeleteResponse>();
}

/**
 * 重命名会话（PATCH /v1/sessions/{sid}）：写入自定义展示标题。
 *
 * 纯元数据更新，不触碰容器 / WS 通道，故只读（已关闭 / 已删除）会话同样可改。
 * 传空串（去空白后）表示清除自定义标题，列表回退首轮 prompt。
 * 返回更新后的会话详情（`title` 为落库后的值），供前端校正乐观更新。
 */
export async function renameSession(sid: string, title: string): Promise<SessionResponse> {
  const body: SessionRenameRequest = { title };
  return api
    .patch(`${API_BASE_PATH}/v1/sessions/${sid}`, { json: body })
    .json<SessionResponse>();
}

/** Activate a COLD session — load from MinIO + assign warm pool container. */
export async function activateSession(sid: string): Promise<SessionResponse> {
  return api.post(`${API_BASE_PATH}/v1/sessions/${sid}/activate`).json<SessionResponse>();
}

/** Deactivate a LIVE session — save to MinIO + release container.
 *
 * `force=true` 时允许后端中断该会话此刻正在生成的轮次（仅用于本页显式
 * 切走/中断自己的会话）；缺省 false 时，后端对生成中的会话返回 409 拒绝。
 */
export async function deactivateSession(
  sid: string,
  opts: { force?: boolean } = {},
): Promise<{ session_id: string; status: string }> {
  return api
    .post(`${API_BASE_PATH}/v1/sessions/${sid}/deactivate`, {
      searchParams: opts.force ? { force: 'true' } : undefined,
    })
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

/** 上传需求说明文档（pdf/docx/pptx/html）：后端保存源文件，Agent 在对话中调用 read-document 技能解析。 */
/**
 * 上传附件到会话。
 *
 * role 决定后端怎么用这份文件：requirement（默认）= 需求说明文档，由 Agent
 * 解析成文字；source = 待改造的页面本身（html / mhtml / 截图），原样交给 Agent。
 * 不传时后端按 requirement 处理，与旧行为一致。
 */
export async function uploadSessionFile(
  sid: string,
  file: File,
  role?: 'requirement' | 'source',
): Promise<UploadDocResponse> {
  const form = new FormData();
  form.append('file', file);
  if (role) form.append('role', role);
  return api
    .post(`${API_BASE_PATH}/v1/sessions/${sid}/files`, { body: form })
    .json<UploadDocResponse>();
}

/** 删除已上传的需求说明文档（源文件与解析出的 markdown 一并清理）。 */
export async function deleteSessionFile(sid: string, filename: string): Promise<void> {
  await api.delete(`${API_BASE_PATH}/v1/sessions/${sid}/files`, {
    searchParams: queryOf({ filename }),
  });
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
  // 无身份时不带 user_login：由后端按 401 拒绝（不带身份的请求不返回数据）
  const login = useAuthStore.getState().guipUser?.loginName;
  const qs = login ? `?user_login=${encodeURIComponent(login)}` : '';
  return `${API_BASE_PATH}/v1/sessions/${sid}/turns/${turnIndex}/artifact${qs}`;
}

/** 视频内嵌播放 URL（mode=stream 走服务端流式，避免 302 CORS，支持 Range）。 */
export function artifactStreamUrl(sid: string, turnIndex: number): string {
  return `${artifactUrl(sid, turnIndex)}&mode=stream`;
}

/**
 * 收藏产物 URL（收藏桶副本，独立于会话产物 —— 会话删除/一月清理后仍可用）。
 * 预览用 mode=stream，下载不带 mode（attachment）。
 */
export function savedArtifactUrl(sid: string, turnIndex: number, mode?: 'stream' | 'source'): string {
  const login = useAuthStore.getState().guipUser?.loginName;
  const parts: string[] = [];
  if (login) parts.push(`user_login=${encodeURIComponent(login)}`);
  if (mode) parts.push(`mode=${mode}`);
  const qs = parts.length ? `?${parts.join('&')}` : '';
  return `${API_BASE_PATH}/v1/sessions/${sid}/turns/${turnIndex}/artifact/saved${qs}`;
}

/** 收藏产物内嵌预览 URL。 */
export function savedArtifactStreamUrl(sid: string, turnIndex: number): string {
  return savedArtifactUrl(sid, turnIndex, 'stream');
}

/** 触发浏览器下载收藏产物：文件名同 downloadArtifact —— 交给服务端
 *  Content-Disposition（收藏接口同样返回 attachment + 真实文件名）。 */
export function downloadSavedArtifact(sid: string, turnIndex: number, filename?: string): void {
  const a = document.createElement('a');
  a.href = savedArtifactUrl(sid, turnIndex);
  if (filename) a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
}

/** 产物源码 URL（mode=source 返回文本；html 类产物供「源码」tab 展示）。 */
export function artifactSourceUrl(sid: string, turnIndex: number): string {
  return `${artifactUrl(sid, turnIndex)}&mode=source`;
}

/**
 * 触发浏览器下载产物：<a download> 直链由浏览器流式落盘
 *（不再 fetch→blob 全量内存缓冲；A2/C1）。
 *
 * 不设 a.download（除非调用方显式传 filename）：后端下载接口已带正确的
 * Content-Disposition: attachment; filename="<真实文件名>"（如 index.html /
 * diagram.svg / output.mp4），显式 a.download 会覆盖服务端文件名 —— 此前
 * 兜底写成 .mp4，导致 HTML/SVG 产物也存成 .mp4 无法打开。
 * 跨域下载场景下 a.download 本就被忽略（同源策略），走服务端文件名最稳。
 */
export function downloadArtifact(sid: string, turnIndex: number, filename?: string): void {
  const a = document.createElement('a');
  a.href = artifactUrl(sid, turnIndex);
  // 仅当调用方确知目标文件名时显式命名；默认交给 Content-Disposition
  if (filename) a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
}

// ── 个人空间：作品收藏与任务统计 ────────────────────────────────────

/** 收藏某轮产物到个人空间（幂等；产物按会话+轮次定位，收藏并入轮次行）。 */
export async function saveArtifact(
  sid: string,
  turnIndex: number,
): Promise<SavedArtifact> {
  return api
    .post(`${API_BASE_PATH}/v1/sessions/${sid}/turns/${turnIndex}/artifact/save`)
    .json<SavedArtifact>();
}

/** 取消收藏。 */
export async function unsaveArtifact(sid: string, turnIndex: number): Promise<void> {
  await api.delete(`${API_BASE_PATH}/v1/sessions/${sid}/turns/${turnIndex}/artifact/save`);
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

/**
 * 个人空间 tab 徽章计数（各能力域产物数 + 收藏数）。
 * 一次请求出全部能力域，替代逐域 aggregate 的 1+N 请求，
 * 使未点开的 tab 也能直接显示数量。
 */
export async function getArtifactCounts(signal?: AbortSignal): Promise<ArtifactCounts> {
  return api
    .get(`${API_BASE_PATH}/v1/users/me/artifact-counts`, { signal })
    .json<ArtifactCounts>();
}

/** 全站统计（管理员视角）：所有用户作品数 / 收藏数聚合，不依赖任务表。 */
export async function getSiteStats(): Promise<SiteStats> {
  return api.get(`${API_BASE_PATH}/v1/stats/all`).json<SiteStats>();
}
