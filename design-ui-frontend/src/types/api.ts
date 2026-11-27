// REST API 请求 / 响应类型 — 与 session-service `app/schemas.py` 对齐。

import type { GenerationMode, PermissionPolicy, Session, SessionStatus, SessionType } from './session';
import type { TurnStatus } from './conversation';

export interface SessionCreateRequest {
  session_type: SessionType;
  generation_mode?: GenerationMode;
  permission_policy: PermissionPolicy;
  extra_oh_args: string[];
  /** OpenHarness 主 agent 模型（网关路由 value，如 glm5.1）；建会话时注入 --model。 */
  model?: string;
  /** GUIP 登录名（内网环境真实值，dev 时降级默认值）。 */
  login_name?: string;
  /** GUIP 中文姓名（内网环境真实值，dev 时降级默认值）。
   *  中文不能走请求头（Headers 仅允许 ISO-8859-1），故随创建会话 body 传递。 */
  user_name?: string;
  /** GUIP 所属机构（中文，同 user_name：随 body 传递，可缺省）。 */
  linked_org_name?: string;
}

export interface TurnSubmitRequest {
  text: string;
}

/** 重命名会话请求体（PATCH /v1/sessions/{sid}）：空串 = 清除自定义标题（回退首轮 prompt）。 */
export interface SessionRenameRequest {
  title: string;
}

export type SessionResponse = Session;

/** 会话摘要（GET /v1/sessions 列表项，§2.6）：不含 permission_policy/ws_url 等 detail 独有字段。 */
export interface SessionSummary {
  session_id: string;
  status: SessionStatus;
  session_type: SessionType;
  generation_mode?: GenerationMode;
  /** 首轮 prompt 截断 80 字符；0 轮会话为 null。 */
  title: string | null;
  turn_count: number;
  /** 会话当前使用的模型（null=后端默认）；切换会话时用于回显下拉。 */
  model?: string | null;
  /** 是否可连 WS 复活继续对话（前端决策只用此字段，不解读 status）。 */
  resumable: boolean;
  /** 是否只读（仅可查历史，不可再交互）。 */
  read_only: boolean;
  /** 是否有轮次正在生成（跨标签页全局判据，供让位/释放跳过他页生成中会话）。 */
  busy?: boolean;
  created_at: string;
  last_active_at: string;
}

export interface SessionListResponse {
  items: SessionSummary[];
  total: number;
  limit: number;
  offset: number;
}

/** 单条工具过程事件（对应后端 turn_events 行，历史回显用）。 */
export interface ToolEventResponse {
  /** 轮次内序号，保证回显顺序与真实执行顺序一致。 */
  seq: number;
  /** call=工具发起，result=工具返回。 */
  kind: 'call' | 'result';
  tool_name: string;
  is_error: boolean;
  /** call → { input }；result → { output }；内容已裁剪，超限时为 null。 */
  payload: { input?: Record<string, unknown>; output?: string } | null;
  /** 单轮事件量超上界被降级（仅保留工具名与成败）时为 true。 */
  truncated: boolean;
}

export interface TurnResponse {
  turn_id: string;
  turn_index: number;
  status: TurnStatus;
  prompt: string;
  assistant_text: string | null;
  error_message: string | null;
  /** 该轮次是否注册了产物；旧后端可能缺失。 */
  has_artifact?: boolean;
  /** 产物真实文件名（如 index.html），仅用于展示；定位产物仍按 conversation + turn_index。 */
  filename?: string | null;
  /** 收藏标记（个人空间）：非 null = 已收藏（ISO 时间）；重开会话据此点亮收藏按钮。 */
  saved_at?: string | null;
  /** 工具调用过程明细（按 seq 升序）；旧轮次无事件时为空数组。 */
  tool_events?: ToolEventResponse[];
  started_at: string;
  finished_at: string | null;
}

/** 轮次历史列表（GET /{sid}/turns，§2.7）：按 turn_index 升序，游标分页。 */
export interface TurnListResponse {
  items: TurnResponse[];
  /** 该会话轮次总数（不受游标影响）。 */
  total: number;
}

export interface DeleteResponse {
  session_id: string;
  status: SessionStatus;
  /** 软删除的权威信号：删除后恒为 true，status 保持原生命周期值。 */
  deleted: boolean;
  message: string;
}

/** 需求文档上传结果（源文件由 Agent 在对话中调用 read-document 技能解析）。 */
export interface UploadDocResponse {
  filename: string;
  /** 相对会话工作区的源文件路径，如「requirement-docs/需求说明.pdf」 */
  path: string;
  size: number;
  /**
   * Agent 解析产物的预期路径（与源文件同目录、同名 .md），如「requirement-docs/需求说明.md」。
   * role=source 时为空串：待编辑页面不做文本解析，没有对应的 .md。
   */
  markdown_path: string;
  /** 上传角色：requirement=需求文档（默认）；source=待编辑页面本身（html/mhtml/png/jpg） */
  role?: 'requirement' | 'source';
  message: string;
  /** 本次上传（含淘汰）后会话内当前留存的源文件总数 */
  total?: number;
  /** 本次上传触发自动淘汰的源文件名（超出会话上限的最旧文件），需移除对应附件卡 */
  evicted?: string[];
  /** 是否已镜像到会话容器；false 表示仅保存成功，下一轮提交前会重试同步 */
  synced?: boolean;
}

export interface HealthResponse {
  status: string;
  db: string;
  redis: string;
}

export interface ReadyResponse {
  status: string;
  db: string;
  redis: string;
  live_sessions: number;
  capacity: number;
}

/** 后端错误体：detail 为纯文本或结构化 { code, message }（如配额类 403）。 */
export interface ApiErrorBody {
  detail?: string | { code?: string; message?: string };
}

// ── 个人空间：作品收藏与任务统计 ────────────────────────────────────

/** 作品大类（由后端会话技能类型映射）。 */
export type ArtifactKind = 'html' | 'video' | 'drawio' | 'other';

/** 收藏条目 —— 数据源为已收藏的轮次行（收藏并入轮次，无独立收藏表）。 */
export interface SavedArtifact {
  conversation_id: string;
  turn_index: number;
  skill: string;
  kind: ArtifactKind;
  title: string | null;
  filename: string | null;
  file_size_bytes: number | null;
  saved_at: string;
  /** 产物完成时间（轮次 finished_at）；空时前端回退 saved_at。 */
  finished_at?: string | null;
}

export interface SavedArtifactListResponse {
  items: SavedArtifact[];
  total: number;
  limit: number;
  offset: number;
}

/** 完成数（作品数）与收藏数分开展示。 */
export interface UserStats {
  completed_count: number;
  saved_count: number;
}

/**
 * 个人空间 tab 徽章计数（GET /v1/users/me/artifact-counts）。
 * 一次请求取回各能力域产物数与收藏数，避免逐域 aggregate 的 1+N 请求。
 */
export interface ArtifactCounts {
  /** session_type → 产物数；无产物的能力域缺省，前端按 0 处理。 */
  artifact_counts: Record<string, number>;
  saved_count: number;
}

/** 单用户（按 login_name 聚合）的作品 / 收藏明细。 */
export interface UserStatsItem {
  login_name: string;
  user_name: string | null;
  completed_count: number;
  saved_count: number;
}

/** 按技能聚合的作品 / 收藏明细。 */
export interface SkillStatsItem {
  skill: string;
  kind: ArtifactKind | null;
  completed_count: number;
  saved_count: number;
}

/** 全站聚合（管理员视角）：不引入任务表，复用 turn_artifacts / saved_artifacts。 */
export interface SiteStats {
  total_completed_count: number;
  total_saved_count: number;
  user_count: number;
  by_user: UserStatsItem[];
  by_skill: SkillStatsItem[];
}

// ── 分模块使用统计（GET /v1/stats/overview）────────────────────────

/** 单模块统计（key 为展示短名 ui/drawio/video，session_type 为后端枚举值）。 */
export interface ModuleStatsItem {
  key: string;
  session_type: string;
  /** 访问数：每次进入模块 +1（累计）。 */
  access_count: number;
  /** 会话数：累计创建的 Session 数（软删除不扣除）。 */
  session_count: number;
  /** 对话轮数：累计产生的对话轮数（软删除不扣除）。 */
  turn_count: number;
  /** 成果数：有产物的轮次行数（一轮一个产物；视频只计最新一轮）。 */
  artifact_count: number;
  /** 活跃量：进入过模块的去重用户数（点击侧，跨模块/跨天可加）。 */
  active_user_count: number;
  /** 实际量：产生过会话的去重用户数（会话侧，不可加）。 */
  actual_user_count: number;
}

/** 累计口径的模块统计：在通用指标上补充「多轮深度」（仅 /overview 返回）。 */
export interface ModuleStatsOverviewItem extends ModuleStatsItem {
  /** 曾在该模块做到第 2 轮的去重用户数（turn_index >= 1，序号从 0 起）。 */
  round2_user_count: number;
  /** 曾在该模块做到第 3 轮的去重用户数（turn_index >= 2）。 */
  round3_user_count: number;
}

/** 分模块使用统计：三模块明细 + 合计。 */
export interface ModuleStatsOverview {
  modules: ModuleStatsOverviewItem[];
  totals: {
    access_count: number;
    session_count: number;
    turn_count: number;
    artifact_count: number;
    active_user_count: number;
    actual_user_count: number;
    /** 做到第 2 轮的去重用户数（跨模块去重，不可由各模块求和得到）。 */
    round2_user_count: number;
    /** 做到第 3 轮的去重用户数（同上）。 */
    round3_user_count: number;
  };
}
