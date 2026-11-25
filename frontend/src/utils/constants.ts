// 全局常量：白名单参数、WS 关闭码映射、心跳/重连/渲染节流参数等。

/** 平台入口前缀：所有对外请求（API / WS / 健康检查）都必须携带该前缀
 * （生产网关仅接受 /design_agent/* 与 /ui_agent/* 请求，见 nginx/gateway.conf）。
 *
 * 取自 vite 的 BASE_URL（= vite.config.ts 的 base，含尾斜杠），与静态资源引用、
 * 路由 basename 同源：换入口前缀只需改 vite.config.ts 的 base，这里自动跟随。
 * MUST NOT 改回字面量 —— 只改 base 而漏改这里，页面能正常打开但所有 API/WS
 * 调用会 404（静态资源走 base、接口走这里，两者一旦分叉症状极隐蔽）。 */
export const API_BASE_PATH = import.meta.env.BASE_URL.replace(/\/$/, '');

/** 允许的 extra_oh_args 白名单（与后端 app/security.py::ALLOWED_OH_FLAGS 一致）。
 *  value 表示该 flag 是否消费后续一个值。 */
export const ALLOWED_OH_FLAGS: Record<string, boolean> = {
  '--temperature': true,
  '--max-turns': true,
  '--model': true,
  '--no-cache': false,
  '--verbose': false,
  '--effort': true,
};

/** flag -> [类型, 最大长度]（与后端 TYPED_FLAGS 一致）。 */
export const TYPED_FLAGS: Record<string, ['float' | 'int' | 'str', number]> = {
  '--temperature': ['float', 50],
  '--max-turns': ['int', 10],
  '--model': ['str', 256],
  '--effort': ['str', 16],
};

/** 禁止出现在参数值中的 shell 元字符（与后端 _SHELL_METACHARS 一致）。 */
export const SHELL_METACHARS = ';&|`$(){}[]<>#!~\n\r\t\\"\'';

/** WebSocket 关闭码 → 语义（与 app/routers/ws.py 一致）。 */
export const WS_CLOSE_CODES = {
  NORMAL: 1000,
  ABNORMAL: 1006,
  /** 会话未活跃（COLD，resume=false 准入被拒）：前端应带 resume=true 重连唤醒。 */
  SESSION_COLD: 3001,
  /** 会话已释放（无操作驱逐 / 崩溃与超时收敛后的 COLD 收尾；后端先发
   *  session_evicted 帧再关闭）：前端冻结自动重连，提交消息时唤醒。 */
  NO_ACTIVITY_EVICTED: 4001,
  BAD_REQUEST: 4400,
  AUTH_FAILED: 4401,
  SESSION_CLOSED: 4403,
  SESSION_NOT_FOUND: 4404,
  RATE_LIMITED: 4429,
  /** 租户并发配额已满且无可让位会话（准入失败，不自动重连）。 */
  QUOTA_EXCEEDED: 4430,
  SERVER_ERROR: 4500,
  /** 节点容量已满（队满/排队超时，对应 REST 503）。 */
  CAPACITY_FULL: 4503,
} as const;

export const WS_CLOSE_MESSAGES: Record<number, string> = {
  [WS_CLOSE_CODES.BAD_REQUEST]: '无效的会话 ID',
  [WS_CLOSE_CODES.AUTH_FAILED]: 'API Key 无效，请重新认证',
  [WS_CLOSE_CODES.SESSION_CLOSED]: '会话已关闭',
  [WS_CLOSE_CODES.SESSION_NOT_FOUND]: '会话不存在',
  [WS_CLOSE_CODES.RATE_LIMITED]: '连接过于频繁，已被限流，稍后将自动重试',
  [WS_CLOSE_CODES.NO_ACTIVITY_EVICTED]: '会话已释放，发送消息将自动唤醒',
  [WS_CLOSE_CODES.SERVER_ERROR]: '会话暂不可用（服务端错误）',
};

/**
 * 并发占位未归还时的统一提示（唯一文案）。
 *
 * 同一根因（上一个会话正在释放 / 正在重注水，槽位还没归还）会在两个出口暴露：
 * ① 新建会话 POST /v1/sessions 被 429 拒（api/client.ts::mapCreateError）；
 * ② 新会话 WS 建连被后端准入拒（error 帧 QUOTA_EXCEEDED + close 3001）。
 * 两处共用本常量，避免用户在同一个"交接瞬间"看到两种不同措辞的弹窗。
 */
export const CONCURRENCY_BUSY_MESSAGE = '上一个会话仍在释放中，请稍候重试（并发槽位未归还）';

/** 新建会话遇 429（并发槽位未归还）时的自动重试等待：先等一拍再重试一次。 */
export const CREATE_RETRY_DELAY_MS = 1_500;

/** WS 建连/重连遇交接闸门关闭（有会话正在释放）时的延后重试间隔。 */
export const GATE_RETRY_DELAY_MS = 800;

/** 准入失败 reason 常量 → 中文文案（error 帧 code / close reason，F3.0 契约优先）。 */
export const WS_ADMISSION_MESSAGES: Record<string, string> = {
  TENANT_QUOTA_EXCEEDED: CONCURRENCY_BUSY_MESSAGE,
  /** 后端实际下发的 code 为 QUOTA_EXCEEDED（契约名为 TENANT_QUOTA_EXCEEDED，兼容两键）。 */
  QUOTA_EXCEEDED: CONCURRENCY_BUSY_MESSAGE,
  /** 容量满/排队超时（如切换会话时旧容器未释放）：只提示一次，不自动重连。 */
  CAPACITY_FULL: '服务容量已满：其他会话可能仍占用容器，请稍后重试或等待其任务完成',
  SESSION_UNAVAILABLE: '会话复活失败，可稍后重试或新建会话',
  /** 3001：resume=false 连接 COLD 会话被拒——前端会以 resume=true 自动唤醒，此处仅兜底提示。 */
  SESSION_COLD: '会话已冷却，正在自动唤醒（从快照重建容器，可能需要数十秒）…',
};

/** 后端业务错误码（Change2/Change3 错误边界契约）：经 error 帧 `code` 区分，
 *  不经过自定义 close code。命中时 UI 同时展示 code + message 并上抛 toast。 */
export const BACKEND_FAILURE_CODES = new Set<string>([
  'BACKEND_START_FAILED',
  'RECOVERY_FAILED',
]);

/** 后端业务失败码 → 中文标签（error 帧带这些 code 时展示中文而非英文 code）。 */
export const BACKEND_FAILURE_LABELS: Record<string, string> = {
  BACKEND_START_FAILED: '后端启动失败',
  RECOVERY_FAILED: '会话恢复失败',
};

// ---- 心跳 / 重连 ----
export const HEARTBEAT_INTERVAL_MS = 30_000;
/** 连续 N 次 ping 无 pong 判定死连接。 */
export const HEARTBEAT_MAX_MISSED = 3;
export const RECONNECT_BASE_DELAY_MS = 1_000;
export const RECONNECT_MAX_DELAY_MS = 30_000;
export const RECONNECT_MAX_ATTEMPTS = 10;
/** 4429 限流后每次重试等待。 */
export const RATE_LIMIT_RETRY_DELAY_MS = 60_000;
/** 4429 限流最大有界重试次数，超限转 failed。 */
export const RATE_LIMIT_MAX_RETRIES = 2;
/** 4500 会话不可用重试间隔（固定非指数）。 */
export const CAPACITY_RETRY_DELAY_MS = 15_000;
/** 4500 会话不可用最大有界重试次数（覆盖 rehydrate 瞬态竞争），超限转 failed。 */
export const UNAVAILABLE_MAX_RETRIES = 2;
/** 唤醒等待超过该时长追加「仍在排队/冷启动中」提示（纯前端计时）。 */
export const WAKEUP_SLOW_HINT_MS = 30_000;

// ---- 会话切换：旧会话释放确认（切走即释放 → 新会话接入严格串行）----
/** deactivate **请求**超时上限（后端存档偶发慢）。超时/失败不视为已释放 ——
 *  槽位是否归还一律由「服务端自报已离开 live」裁决（见下）。 */
export const RELEASE_CONFIRM_TIMEOUT_MS = 20_000;
/** 确认槽位已归还的轮询预算：严格串行下这就是新会话开始建连的最晚时刻。 */
export const RELEASE_CONFIRM_MAX_MS = 60_000;
/** 确认轮询初始间隔与上限（退避，避免长等待时刷爆接口）。 */
export const RELEASE_CONFIRM_POLL_INTERVAL_MS = 400;
export const RELEASE_CONFIRM_POLL_MAX_INTERVAL_MS = 2_000;
/** 闸门兜底（死锁保护，必须大于「请求超时 + 确认预算」）：到点强制放行，
 *  正常路径永远走不到这里 —— 放行判据是服务端确认，不是计时。 */
export const RELEASE_GATE_MAX_MS = 90_000;
/** 新建闸门兜底：创建请求（含 429 重试）绝不能把建连永久挡住，到点强制放行。 */
export const CREATE_GATE_MAX_MS = 60_000;
/**
 * 会话就绪兜底：容器 spawn 中后端 pump_ready 直接 return，不发 session_ready
 * （backend: turn.py::pump_ready 的 adapter=None 分支，就绪信号要等首条消息）。
 * 通道建立后到点仍未收到就绪信号则按可用处理，避免永久停在「接入中」。
 */
export const WS_READY_FALLBACK_MS = 15_000;

// ---- BFCache 唤醒探测（ws-bfcache-reconnect）----
/** probe：发送 ping 后在超时内未收到 pong 即判定为「假死/被 BFCache 冻结」并强制重连。 */
export const PROBE_TIMEOUT_MS = 4_000;
/** 多生命周期事件（pageshow/visibilitychange/online）集中去抖，避免重复 probe。 */
export const PROBE_DEBOUNCE_MS = 1_000;

// ---- 流式渲染批量 flush（design D6）----
export const STREAM_FLUSH_INTERVAL_MS = 50;
export const STREAM_FLUSH_CHAR_THRESHOLD = 384;

// ---- 健康轮询 ----
export const HEALTH_POLL_INTERVAL_MS = 30_000;
/** 连续失败 N 次视为服务异常。 */
export const HEALTH_FAIL_THRESHOLD = 3;

// ---- 审批超时（后端 300s 视为拒绝）----
export const APPROVAL_TIMEOUT_S = 300;
/** 剩余 50s 时开始倒计时警告。 */
export const APPROVAL_WARN_AT_S = 250;

// ---- 输入 ----
export const MAX_INPUT_LENGTH = 32_000;

// `/` 命令表已统一到 utils/slashCommands.ts

// ---- localStorage keys ----
export const STORAGE_KEYS = {
  /** 选中会话 ID 持久化（启动恢复选中，F1.7）。 */
  currentSessionId: 'da.currentSessionId',
  /** OpenHarness 主 agent 模型选择持久化（新建会话默认值 / 会话内切换回显）。 */
  model: 'da.model',
  /** 执行策略持久化（平台级，跨会话保留）。 */
  executionPolicy: 'da.executionPolicy',
  /** 新建 UI 原型会话的默认生成模式。 */
  generationMode: 'da.generationMode',
} as const;

/** 已废弃的 localStorage 会话 ID 缓存 key（列表已服务端权威化），启动时清除。 */
export const LEGACY_SESSION_IDS_KEY = 'da.sessionIds';
