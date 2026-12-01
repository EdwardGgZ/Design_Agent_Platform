// 会话领域类型 — 与 session-service `app/schemas.py::SessionResponse` 对齐。

export type SessionStatus =
  | 'creating'
  | 'live'
  | 'cold'
  | 'closed';

// 执行策略：full_auto（无值守）/ default（审批需客户端回复）。
export type PermissionPolicy = 'full_auto' | 'default';

/** 原型生成模式；会话创建后不可变。 */
export type GenerationMode = 'default' | 'pc' | 'mobile';

export const GENERATION_MODE_LABELS: Record<GenerationMode, string> = {
  default: '默认生成',
  pc: '行内 PC 端规范',
  mobile: '行内移动端规范',
};

/** 设计技能类型 — 与 session-service `SessionType` 枚举对齐（新增类型必须同步此处） */
export type SessionType =
  | 'design-taste-frontend'
  | 'design-taste-frontend-edit'
  | 'drawio-skill'
  | 'hyperframes';

/** 技能类型信息（GET /v1/sessions/skill-types） */
export interface SkillTypeInfo {
  type: SessionType;
  display_name: string;
  description: string;
  default_permission_policy: PermissionPolicy;
}

/** 模型类型信息（GET /v1/sessions/model-types，后端读 MODELS 注册表）。 */
export interface ModelTypeInfo {
  /** 传给 oh 的 --model 名称（网关按此路由到具体模型）。 */
  value: string;
  label: string;
  description: string;
  /** 是否多模态（MODELS 的 multimodal 标记）。 */
  multimodal: boolean;
  /** 允许使用该模型的 session_type 列表；空数组或未填表示所有界面通用。 */
  session_types?: string[];
}

export interface Session {
  session_id: string;
  status: SessionStatus;
  session_type: SessionType;
  generation_mode?: GenerationMode;
  turn_count: number;
  created_at: string;
  last_active_at: string;
  // 列表接口新增（detail 接口不返回 → merge 时保留旧值，F1.1）
  title?: string | null;
  resumable?: boolean;
  read_only?: boolean;
  // detail 接口独有（summary 不返回 → 选中时懒加载，F1.4）
  permission_policy?: PermissionPolicy;
  /**
   * 该会话当前使用的模型（后端 extra_args 的 `--model`；null=后端默认）。
   * 运行时 `/model` 切换后随之变化 —— 下拉在「切换会话」时以它回显，
   * 避免沿用平台级默认偏好造成显示态漂移。
   */
  model?: string | null;
  oh_session_id?: string | null;
  ws_url?: string | null;
  // GUIP 用户身份（内网环境真实值，dev 时降级默认值）
  login_name?: string;
  user_name?: string;
  linked_org_name?: string;
  /** 乐观占位（新建中）：仅存在于本地列表，创建落地后由真实会话替换、失败即移除。 */
  optimistic?: boolean;
  /**
   * 该会话此刻是否有轮次正在生成（后端 LiveSession.busy 的映射）。
   * 跨标签页全局判据：任一页面驱动该会话跑轮次即为 true。用于「切走/新建
   * 让位」跳过他页正在生成的会话，避免静默打断（后端 deactivate 另有硬守卫）。
   */
  busy?: boolean;
}

/** 终态会话（不再可交互，不建立 WS）。 */
export const TERMINAL_SESSION_STATUSES: readonly SessionStatus[] = [
  'closed',
];

/** 仅服务存量 status 展示逻辑；职责不再扩大、不新增调用点。 */
export function isSessionTerminal(status: SessionStatus): boolean {
  return TERMINAL_SESSION_STATUSES.includes(status);
}

// ---- 语义谓词：业务判断与内部 status 枚举解耦，
// 建连/只读/唤醒各走专属谓词互不复用；后端加态只改这里的映射。----

/**
 * 是否允许建立 WS（WS 建连门控的唯一入口）。
 * `resumable === true`；字段缺失（仅有 detail 数据的旧后端）回退 `!isSessionTerminal`。
 */
export function canConnectSession(session: Session): boolean {
  if (session.resumable !== undefined) return session.resumable;
  return !isSessionTerminal(session.status);
}

/**
 * 是否只读回看（输入禁用、只读徽标、LifecycleNotice 文案）。
 * `read_only === true`；字段缺失时回退终态 status 判定。
 */
export function isReadonlySession(session: Session): boolean {
  if (session.read_only !== undefined) return session.read_only;
  return isSessionTerminal(session.status);
}

/**
 * 是否可从 cold 唤醒继续对话（卡片可点击性、唤醒流程门槛）。
 * 语义边界（rev2）：现行契约下 `read_only=true` 必然 `resumable=false`，
 * `!isReadonlySession` 一项是防御性冗余；若未来权限模型扩展出
 * `read_only=true && resumable=true` 并存态（如「只读但可唤醒查看实时状态」），
 * 必须重新定义本谓词而非在调用点打补丁。
 */
export function canResumeSession(session: Session): boolean {
  return canConnectSession(session) && !isReadonlySession(session);
}
