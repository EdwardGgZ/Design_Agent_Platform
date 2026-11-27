// 平台抽象层四域契约（ design-agent-platform §四域抽象接口）。
// 呈现层只消费本文件的接口；真实 session-service / demo 内存模拟的差异
// 由 sessionServiceAdapter / demoAdapter 吸收，禁止组件直接触碰 REST/WS。

import type { ComponentType } from 'react';
import type { ApprovalReply } from '../types/ws';
import type { GenerationMode } from '../types/session';

// ---- 会话域 ----

/** 会话摘要（平台层视图；与 types/session.ts::Session 字段兼容）。 */
export interface SessionSummary {
  session_id: string;
  status: string;
  turn_count: number;
  created_at: string;
  last_active_at: string;
  /** 会话设计技能类型（模块域过滤依据，映射后端 SessionType 枚举）。 */
  session_type?: string;
  generation_mode?: GenerationMode;
  title?: string | null;
  resumable?: boolean;
  read_only?: boolean;
  /** 会话当前使用的模型（null=后端默认）；切换会话时用于回显下拉。 */
  model?: string | null;
  /** 是否有轮次正在生成（跨标签页全局判据，供让位/释放跳过他页生成中会话）。 */
  busy?: boolean;
}

export interface TurnRecord {
  turn_index: number;
  user_text: string | null;
  assistant_text: string | null;
  finished_at?: string | null;
  has_artifact?: boolean;
  /** 产物真实文件名（仅展示用；定位仍按会话 + 轮次）。 */
  filename?: string | null;
  interrupted?: boolean;
}

export interface CreateSessionOptions {
  title?: string;
  /** 会话对应的设计技能类型（由 AgentRegistry 自动确定，不可用户选择）。 */
  sessionType?: string;
  /** 原型生成模式；仅 UI 原型模块使用 pc/mobile。 */
  generationMode?: GenerationMode;
  /** OpenHarness 主 agent 模型（建会话时注入 extra_oh_args `--model`）。 */
  model?: string;
  extraOhArgs?: string[];
  /** 执行策略（平台级，默认 full_auto）：full_auto 全自动 / default 交互审批（与 openharness 一一对应）。 */
  permissionPolicy?: 'full_auto' | 'default';
  /** 授权中断以新建：本登录名下正生成中的会话（含其他模块 / 其他前端）先中断
   *  再创建（后端 yield_for_login(force)）。仅在用户经「确认中止会话」后置 true。 */
  force?: boolean;
}

export interface SessionPage {
  sessions: SessionSummary[];
  total: number;
}

export interface TurnPage {
  turns: TurnRecord[];
  total: number;
}

/** 会话域 provider：list/create/get/rename/close/activate/deactivate/listTurns/openChannel。 */
export interface SessionProvider {
  /** session_type 过滤：能力域只返回本域会话（如页面设计域只返回 design-taste-frontend）。 */
  list(params?: { limit?: number; offset?: number; session_type?: string }): Promise<SessionPage>;
  create(opts?: CreateSessionOptions): Promise<SessionSummary>;
  get(sessionId: string): Promise<SessionSummary>;
  close(sessionId: string): Promise<void>;
  /** 重命名会话（自定义展示标题）；传空串恢复默认标题（回退首轮 prompt）。 */
  rename(sessionId: string, title: string): Promise<SessionSummary>;
  /** Activate a COLD session: load from MinIO + assign warm pool container. */
  activate(sessionId: string): Promise<SessionSummary>;
  /** Deactivate a LIVE session: save to MinIO + release container.
   * `force=true` 允许后端中断生成中的轮次（本页显式切走/中断自己会话时用）。 */
  deactivate(sessionId: string, opts?: { force?: boolean }): Promise<void>;
  /** Get session archive metadata from MinIO. */
  getMinioHistory?(sessionId: string): Promise<Record<string, unknown>>;
  /** List all archived sessions from MinIO for the current tenant. */
  listMinioSessions?(): Promise<SessionSummary[]>;
  listTurns(
    sessionId: string,
    params?: { after_index?: number; limit?: number },
  ): Promise<TurnPage>;
  /** 打开对话通道（demo 为内存模拟，真实为 WS）。 */
  openChannel(sessionId: string): TurnStream;
}

// ---- 对话域（TurnStream）----

/**
 * TurnStream 事件模型（demo 与真实通道 MUST 同构）：
 * ready/delta/tool/todo/approval/complete/error/closed。
 */
export type TurnStreamEvent =
  | { type: 'ready'; sessionId?: string }
  | {
      type: 'delta';
      turnIndex: number;
      text: string;
      final: boolean;
      /** final 帧的权威全文（覆盖语义，非追加）。 */
      fullText?: string;
    }
  | {
      type: 'tool';
      phase: 'start' | 'end';
      turnIndex: number;
      toolName: string | null;
      toolInput?: Record<string, unknown> | null;
      output?: string | null;
      isError?: boolean;
    }
  | { type: 'todo'; turnIndex: number; markdown: string | null }
  | {
      type: 'approval';
      turnIndex: number;
      requestId: string | null;
      modal: Record<string, unknown> | null;
    }
  | {
      type: 'complete';
      turnIndex: number;
      assistantText?: string | null;
      hasArtifact: boolean;
      /** 产物真实文件名（仅展示用；定位仍按会话 + 轮次）。 */
      filename?: string | null;
      interrupted: boolean;
    }
  | { type: 'error'; message: string; code?: string; turnIndex?: number; fatal: boolean }
  | { type: 'closed'; code: number; reason?: string };

/** TurnStream 事件类型集合（契约测试比对 demo/真实通道同构性）。 */
export const TURN_STREAM_EVENT_TYPES = [
  'ready',
  'delta',
  'tool',
  'todo',
  'approval',
  'complete',
  'error',
  'closed',
] as const;

export type TurnStreamEventType = (typeof TURN_STREAM_EVENT_TYPES)[number];

/** 通道连接状态（demo 通道恒 ready 直至 close）。 */
export type ChannelState =
  | 'idle'
  | 'connecting'
  | 'ready'
  | 'reconnecting'
  | 'failed'
  | 'closed';

/** 对话通道：submit/interrupt/approve/on/close/state。 */
export interface TurnStream {
  submit(text: string): boolean;
  interrupt(): boolean;
  approve(requestId: string, allowed: boolean, reply?: ApprovalReply, answer?: string): boolean;
  on(handler: (event: TurnStreamEvent) => void): () => void;
  onState(handler: (state: ChannelState) => void): () => void;
  close(): void;
  readonly state: ChannelState;
}

// ---- 产物域 ----

export interface ArtifactRef {
  sessionId: string;
  turnIndex: number;
  /**
   * 展示名 = 产物真实文件名（后端 artifacts["filename"]，如 index.html）；
   * 数据缺失时回退「会话+轮次」生成的唯一名。**不可用于定位** —— 同名文件
   * 在多轮、跨会话普遍存在，唯一定位键恒为 sessionId + turnIndex。
   */
  name: string;
  mediaType: string;
  finishedAt?: string | null;
  /** 演示数据标识（maturity!==ga 的能力域 MUST 为 true）。 */
  demo?: boolean;
}

export interface AggregateOptions {
  /** 并发拉取上限（默认 4）。 */
  concurrency?: number;
  signal?: AbortSignal;
}

/**
 * 个人空间 tab 徽章计数（跨能力域，一次请求）。
 * 由 fetchSpaceCounts 返回，用于进入个人空间时预取全部 tab 的数量。
 */
export interface SpaceCounts {
  /** session_type → 产物数（缺省即 0）。 */
  bySessionType: Record<string, number>;
  /** 收藏数。 */
  savedCount: number;
}

/** 产物域 provider：listBySession/aggregate/streamUrl/downloadUrl。 */
export interface ArtifactProvider {
  listBySession(sessionId: string): Promise<ArtifactRef[]>;
  /** 跨会话聚合（个人空间 tab 数据源；finished_at 倒序）。 */
  aggregate(opts?: AggregateOptions): Promise<ArtifactRef[]>;
  /** 内嵌播放/预览 URL（真实域走 mode=stream；demo 域可返回 null）。 */
  streamUrl(ref: ArtifactRef): string | null;
  /** 下载直链（demo 域可返回 null → UI 呈现占位下载）。 */
  downloadUrl(ref: ArtifactRef): string | null;
}

// ---- 能力域描述符（AgentRegistry）----

export type AgentMaturity = 'ga' | 'demo' | 'stub';

/** 能力域使用状态：disabled = 暂未开放（入口仅提示、不进入工作台）。 */
export type AgentStatus = 'enabled' | 'disabled';

export interface AgentTheme {
  /** 模块卡片图标区渐变（demo module-card-icon 的 icon-* class）。 */
  iconClass: string;
}

export interface AgentCapabilities {
  /** 是否支持 OpenHarness 主 agent 模型切换。 */
  modelSwitch: boolean;
  /** 是否有审批流。 */
  approvals: boolean;
  /** 是否支持文件上传（false → UI 呈现「暂不支持」）。 */
  upload: boolean;
  /** 预览面板是否提供多轮产物切换条（false → 仅显示当前/最新轮）。默认 true。
   * 文本生成视频域为 false：视频产物按轮重生成，预览只展示最新一轮。 */
  multiRoundPreview?: boolean;
}

export interface AgentProviders {
  session: SessionProvider;
  artifacts: ArtifactProvider;
}

export interface AgentDescriptor {
  /** 能力域唯一 id（video-generation / ui-prototype / drawio-diagram）。 */
  id: string;
  /** 模块名（主页卡片标题 / 面包屑 / 个人空间 tab 名）。 */
  title: string;
  /** 卡片副标题。 */
  subtitle: string;
  /** 卡片描述。 */
  description: string;
  maturity: AgentMaturity;
  /** 模块使用状态（开关）。 */
  status: AgentStatus;
  /** 路由路径（/video、/ui、/drawio）。 */
  route: string;
  /** 进入本能力域前先落到的页内入口（如 /hub 双专区首页）。
   *  配置后主页卡片跳这里，由入口页再进工作台 route；缺省直接进 route。 */
  entryRoute?: string;
  /** 映射到后端 SessionType 枚举值，由路由自动确定，不可用户选择。 */
  sessionType: string;
  theme: AgentTheme;
  /** 该域产物媒体类型（个人空间 tab 过滤依据，首位为默认预览媒体类型）。 */
  artifactMediaTypes: string[];
  capabilities: AgentCapabilities;
  providers: AgentProviders;
  /** 模块页组件（懒加载入口，路由表派生用）。 */
  page: ComponentType;
  /** 个人空间 tab 图标（可选，SpacePage 派生用）。 */
  spaceTabLabel?: string;
  /**
   * 上传文件的语义角色，决定后端怎么用这份附件（默认 requirement）：
   * - requirement：需求说明文档，由 Agent 解析成文字后再设计；
   * - source：待改造的页面本身（html / mhtml / 截图），原样交给 Agent 改。
   * 与后端 ``POST /v1/sessions/{sid}/files`` 的 role 字段一一对应。
   */
  uploadRole?: 'requirement' | 'source';
  /**
   * 不在主页模块卡片里出现（只能从专区首页进入，如 `/hub` 的创作方式卡片）。
   * 只影响入口展示，路由 / 个人空间 tab / 会话过滤照常生效。
   */
  hideFromHome?: boolean;
  /** 智能体头像图片地址（可选，对话区助手头像用；未配置回退为文字徽标「设计」）。 */
  avatar?: string;
  /** 初始「开始会话」页示例提示词（可选，点击填充输入框）。 */
  examples?: string[];
}
