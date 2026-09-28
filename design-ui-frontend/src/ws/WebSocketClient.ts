// WebSocket 客户端封装：自动重连 + 指数退避 + 心跳保活 + 状态通知。
// API Key 认证已移除——用户身份由 query param user_login 传递。
// 协议对齐 src/types/ws.ts（op 帧 + 完整连接状态机），
// 关闭码语义对齐 src/utils/constants.ts::WS_CLOSE_CODES。

import { buildWsUrl } from './protocol';
import type { ClientFrame, ServerFrame, SubmitFrame, WsStatus } from '../types/ws';
import {
  CAPACITY_RETRY_DELAY_MS,
  GATE_RETRY_DELAY_MS,
  HEARTBEAT_INTERVAL_MS,
  HEARTBEAT_MAX_MISSED,
  PROBE_DEBOUNCE_MS,
  PROBE_TIMEOUT_MS,
  RATE_LIMIT_MAX_RETRIES,
  RATE_LIMIT_RETRY_DELAY_MS,
  RECONNECT_BASE_DELAY_MS,
  RECONNECT_MAX_ATTEMPTS,
  RECONNECT_MAX_DELAY_MS,
  UNAVAILABLE_MAX_RETRIES,
  WS_CLOSE_CODES,
} from '../utils/constants';

export interface WebSocketClientOptions {
  sessionId: string;
  /** 每次（重）连时取最新 last_turn_index，用于服务端补发。 */
  getLastTurnIndex: () => number | null;
  /** GUIP 用户登录名（WS query param）。 */
  getLoginName?: () => string | null;
  /** 每次（重）连时取最新 resume 标志（COLD 会话唤醒 → resume=true，后端 rehydrate）。 */
  getResume?: () => boolean;
  /**
   * 建连/重连前的准入询问：交接闸门关闭（有会话正在释放、后端槽位尚未归还）
   * 时返回 false，本次建连延后重试。
   *
   * 必要性：闸门若只挂在 React effect 上，只能拦住"新会话首次建连"；后端主动
   * 促成的重连（会话转 COLD 后 close 3001 → 前端自动带 resume 重连）走的是本
   * 类内部的 connect()，会绕过 effect 抢回槽位，表现为"只有一个会话却报超并发"。
   */
  canConnect?: () => boolean;
  onFrame: (frame: ServerFrame) => void;
  onStatus: (status: WsStatus, detail?: { attempt?: number; closeCode?: number }) => void;
  /** 测试注入用；默认使用全局 WebSocket。 */
  wsFactory?: (url: string) => WebSocket;
}

export class WebSocketClient {
  private ws: WebSocket | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private heartbeatTimer: ReturnType<typeof setInterval> | null = null;
  private missedPongs = 0;
  private reconnectAttempt = 0;
  /** 特殊关闭码各自独立的有界重试计数（4429 限流 / 4500 不可用）。 */
  private rateLimitRetries = 0;
  private unavailableRetries = 0;
  /** 准入拒绝标记（error 帧 QUOTA_EXCEEDED/CAPACITY_FULL 先行后 close(3001)）：
   *  3001 默认语义是 SESSION_COLD 自动重连，此处记录语义关闭码使 3001 转终结态。 */
  private admissionRejected: number | null = null;
  private disposed = false;
  /** 终结态（认证失败/会话终态/配额满/重连耗尽）：探测与自动重连不再复活。 */
  private terminal = false;
  /** 无操作驱逐冻结（4001）：不再自动重连/探测，仅 wake() 可解除并重新连接。 */
  private evicted = false;
  /** BFCache 探测：等待 pong 的定时器 + 防抖时间戳。 */
  private probeTimer: ReturnType<typeof setTimeout> | null = null;
  private lastProbeAt = 0;
  private readonly opts: WebSocketClientOptions;

  constructor(opts: WebSocketClientOptions) {
    this.opts = opts;
  }

  /** 建立连接（幂等：已有连接先清理）。 */
  connect(): void {
    if (this.disposed) return;
    // 交接闸门关闭（有会话正在释放，槽位未归还）：此刻建连会被后端并发准入
    // 拒绝 —— 用户只有一个会话却报「超并发」。延后一拍重试即可；闸门自身带
    // 兜底超时（RELEASE_GATE_MAX_MS），不会把连接永久挡在门外。
    if (this.opts.canConnect && !this.opts.canConnect()) {
      this.scheduleOnce(GATE_RETRY_DELAY_MS);
      return;
    }
    this.teardown();

    const url = buildWsUrl(
      this.opts.sessionId,
      this.opts.getLastTurnIndex(),
      this.opts.getLoginName?.() ?? null,
      undefined,
      this.opts.getResume?.() ?? false,
    );

    this.opts.onStatus('connecting', { attempt: this.reconnectAttempt });

    const wsFactory = this.opts.wsFactory ?? ((u: string) => new WebSocket(u));
    this.ws = wsFactory(url);

    this.ws.onopen = () => {
      this.reconnectAttempt = 0;
      this.missedPongs = 0;
      this.startHeartbeat();
      this.opts.onStatus('ready');
    };

    this.ws.onmessage = (event) => {
      try {
        const frame = JSON.parse(event.data as string) as ServerFrame;
        // 心跳应答：收到 pong 即重置连续缺失计数；探测期收到 → 连接存活
        if (frame.type === 'pong') {
          this.missedPongs = 0;
          this.clearProbe();
        }
        this.opts.onFrame(frame);
      } catch {
        // 忽略无法解析的帧
      }
    };

    this.ws.onclose = (event) => {
      this.stopHeartbeat();
      this.handleClose(event.code);
    };

    this.ws.onerror = () => {
      // onclose 会随后触发，在那里调度重连
    };
  }

  /** 提交用户消息（连接未就绪返回 false）。files 为已上传需求文档的路径列表。 */
  submit(text: string, permissionMode?: string, files?: string[]): boolean {
    const frame: SubmitFrame = { type: 'submit', text };
    if (permissionMode) frame.permission_mode = permissionMode;
    if (files && files.length > 0) frame.files = files;
    return this.send(frame);
  }

  /** 中断当前轮次（连接未就绪返回 false）。 */
  interrupt(): boolean {
    return this.send({ type: 'interrupt' });
  }

  /** 审批回复（连接未就绪返回 false）。 */
  approve(
    requestId: string,
    allowed: boolean,
    reply?: 'once' | 'always' | 'reject',
    answer?: string,
  ): boolean {
    return this.send({ type: 'approve', request_id: requestId, allowed, reply, answer });
  }

  /** 手动重试（4430 配额满 / 4503 容量满 / 重连耗尽后由 UI 触发）。 */
  retry(): void {
    if (this.disposed) return;
    this.terminal = false;
    this.evicted = false;
    this.reconnectAttempt = 0;
    this.rateLimitRetries = 0;
    this.unavailableRetries = 0;
    this.admissionRejected = null;
    this.connect();
  }

  /**
   * 准入拒绝（error 帧 code=QUOTA_EXCEEDED/CAPACITY_FULL/SESSION_UNAVAILABLE）：
   * 后端随后以 3001 关闭。先标记终结态，使 close(3001) 只提示一次、不再自动
   * 向后端发起连接请求（切换会话时旧容器未释放会反复触发该拒绝 → 连续弹窗）。
   */
  rejectAdmission(closeCode: number): void {
    if (this.disposed) return;
    this.admissionRejected = closeCode;
    this.terminal = true;
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }

  /**
   * BFCache / 切后台恢复探测：
   * 页面进入 Back-Forward Cache 时浏览器直接杀死 WS 且不触发 onclose ——
   * 恢复后连接状态仍是假 OPEN，消息黑洞要等 30s×3 心跳超时才被发现。
   * pageshow(persisted) / visibilitychange(visible) / online 时调用：
   * - 非 OPEN → 跳过退避立即重连；
   * - 仍 OPEN → 发探测 ping，PROBE_TIMEOUT_MS 内无 pong 判死强制重连。
   * 终结态不复活；PROBE_DEBOUNCE_MS 防抖（pageshow 与 visibilitychange 接连触发）。
   */
  probeOrReconnect(): void {
    if (this.disposed || this.terminal || this.evicted) return;
    const now = Date.now();
    if (now - this.lastProbeAt < PROBE_DEBOUNCE_MS) return;
    this.lastProbeAt = now;

    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.clearProbe();
      // 不包装 onmessage：connect() 的 onmessage 在收到 pong 时已调用
      // clearProbe()，探测定时器随之取消即可判定连接存活。包装会在每次
      // 「切后台 / 恢复」探测时往调用链上叠一层闭包（成功路径不还原），
      // 长驻页面造成调用开销持续增长。
      this.probeTimer = setTimeout(() => {
        this.probeTimer = null;
        this.forceReconnect();
      }, PROBE_TIMEOUT_MS);
      this.ws.send(JSON.stringify({ type: 'ping' } satisfies ClientFrame));
      return;
    }

    // 非 OPEN：若已有退避重连在排队，提速为立即；空闲/假死则直接连
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.reconnectAttempt = 0;
    this.connect();
  }

  /** 探测判死：绕过 handleClose 的退避，立即重建连接。 */
  private forceReconnect(): void {
    if (this.disposed || this.terminal || this.evicted) return;
    this.clearProbe();
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.ws) {
      const dead = this.ws;
      dead.onopen = null;
      dead.onmessage = null;
      dead.onclose = null;
      dead.onerror = null;
      if (dead.readyState === WebSocket.OPEN || dead.readyState === WebSocket.CONNECTING) {
        dead.close(1000);
      }
      this.ws = null;
    }
    this.stopHeartbeat();
    this.reconnectAttempt = 0;
    this.connect();
  }

  private clearProbe(): void {
    if (this.probeTimer !== null) {
      clearTimeout(this.probeTimer);
      this.probeTimer = null;
    }
  }

  /** 发送客户端帧（JSON 序列化），仅在 OPEN 时发送。 */
  private send(frame: ClientFrame): boolean {
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(frame));
      return true;
    }
    return false;
  }

  /** 关闭码 → 状态机：终结态（认证/会话终态/配额满）不自动重连，可恢复码走各自有界重试。 */
  private handleClose(code: number): void {
    if (this.disposed) return;
    switch (code) {
      case WS_CLOSE_CODES.AUTH_FAILED:
        this.terminal = true;
        this.opts.onStatus('auth_failed', { closeCode: code });
        return;
      case WS_CLOSE_CODES.SESSION_CLOSED:
        this.terminal = true;
        this.opts.onStatus('session_closed', { closeCode: code });
        return;
      case WS_CLOSE_CODES.SESSION_NOT_FOUND:
        this.terminal = true;
        this.opts.onStatus('session_not_found', { closeCode: code });
        return;
      case WS_CLOSE_CODES.QUOTA_EXCEEDED:
        this.terminal = true;
        // 4430 租户并发配额已满：不自动重连，等待手动 retry
        this.opts.onStatus('quota_exceeded', { closeCode: code });
        return;
      case WS_CLOSE_CODES.SESSION_COLD:
        // 3001 双重语义：SESSION_COLD（resume=false 被拒）→ 自动重连唤醒；
        // 准入拒绝（error 帧 QUOTA_EXCEEDED/CAPACITY_FULL 先行）→ 终结态，
        // 只提示一次，不再自动向后端发起连接请求。
        if (this.admissionRejected !== null) {
          this.terminal = true;
          if (this.admissionRejected === WS_CLOSE_CODES.QUOTA_EXCEEDED) {
            this.opts.onStatus('quota_exceeded', { closeCode: this.admissionRejected });
          } else {
            this.opts.onStatus('failed', { closeCode: this.admissionRejected });
          }
          return;
        }
        // 会话冷却中（resume=false 被后端拒绝）：自动重连；重连时 getResume()
        // 返回 true，后端进入 rehydrate（从快照重建容器，可能需要数十秒）。
        this.scheduleReconnect();
        return;
      case WS_CLOSE_CODES.NO_ACTIVITY_EVICTED:
        // 无操作驱逐：冻结自动重连（否则立刻 resume 唤醒，驱逐白做）。
        // 会话已回 COLD，后端已释放容器；用户下次提交时由 wake() 主动唤醒。
        this.evicted = true;
        this.opts.onStatus('evicted', { closeCode: code });
        return;
      case WS_CLOSE_CODES.RATE_LIMITED:
        if (this.rateLimitRetries >= RATE_LIMIT_MAX_RETRIES) {
          this.terminal = true;
          this.opts.onStatus('failed', { closeCode: code });
          return;
        }
        this.rateLimitRetries += 1;
        this.opts.onStatus('rate_limited', { closeCode: code });
        this.scheduleOnce(RATE_LIMIT_RETRY_DELAY_MS);
        return;
      case WS_CLOSE_CODES.CAPACITY_FULL:
        // 4503 节点容量已满：只提示一次、不自动重连（切换会话时旧容器未释放
        // 会反复命中准入 → 连续弹窗）；用户稍后手动 retry。
        this.terminal = true;
        this.opts.onStatus('failed', { closeCode: code });
        return;
      case WS_CLOSE_CODES.SERVER_ERROR:
        if (this.unavailableRetries >= UNAVAILABLE_MAX_RETRIES) {
          this.terminal = true;
          this.opts.onStatus('failed', { closeCode: code });
          return;
        }
        this.unavailableRetries += 1;
        this.opts.onStatus('reconnecting', { attempt: this.unavailableRetries });
        this.scheduleOnce(CAPACITY_RETRY_DELAY_MS);
        return;
      default:
        // 网络抖动 / 服务端正常关闭等：指数退避自动重连（有界）
        this.scheduleReconnect();
    }
  }

  /** 固定间隔重连（限流 / 容量满 / 会话不可用场景，非指数）。 */
  private scheduleOnce(delay: number): void {
    if (this.disposed) return;
    // 覆盖前先取消已排队的旧定时器：否则两个 timer 会各自触发 connect()，
    // 后者 teardown 掉前者刚建立的连接（连接抖动 + 重复 onStatus）。
    if (this.reconnectTimer !== null) clearTimeout(this.reconnectTimer);
    this.reconnectTimer = setTimeout(() => this.connect(), delay);
  }

  /** 指数退避重连：达 RECONNECT_MAX_ATTEMPTS 后转 failed。 */
  private scheduleReconnect(): void {
    if (this.disposed || this.evicted) return;
    if (this.reconnectAttempt >= RECONNECT_MAX_ATTEMPTS) {
      this.terminal = true;
      this.opts.onStatus('failed');
      return;
    }
    const delay = Math.min(
      RECONNECT_BASE_DELAY_MS * 2 ** this.reconnectAttempt,
      RECONNECT_MAX_DELAY_MS,
    );
    this.reconnectAttempt += 1;
    this.opts.onStatus('reconnecting', { attempt: this.reconnectAttempt });
    // 同 scheduleOnce：覆盖前取消旧定时器，避免并发 connect() 互相踩踏。
    if (this.reconnectTimer !== null) clearTimeout(this.reconnectTimer);
    this.reconnectTimer = setTimeout(() => this.connect(), delay);
  }

  /** 心跳保活：HEARTBEAT_MAX_MISSED 次无 pong 判定死连接，强制断开走重连策略。 */
  private startHeartbeat(): void {
    this.stopHeartbeat();
    this.heartbeatTimer = setInterval(() => {
      if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return;
      if (this.missedPongs >= HEARTBEAT_MAX_MISSED) {
        this.ws.close();
        return;
      }
      this.missedPongs += 1;
      this.ws.send(JSON.stringify({ type: 'ping' } satisfies ClientFrame));
    }, HEARTBEAT_INTERVAL_MS);
  }

  private stopHeartbeat(): void {
    if (this.heartbeatTimer !== null) {
      clearInterval(this.heartbeatTimer);
      this.heartbeatTimer = null;
    }
  }

  private teardown(): void {
    this.clearProbe();
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.ws) {
      this.ws.onopen = null;
      this.ws.onmessage = null;
      this.ws.onclose = null;
      this.ws.onerror = null;
      if (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING) {
        this.ws.close(1000);
      }
      this.ws = null;
    }
  }

  /**
   * 无操作驱逐后主动唤醒（提交时触发）：解除冻结并重连。
   * 重连时 getResume() 返回 true（会话已 COLD），后端 rehydrate 重建容器；
   * 就绪以 session_ready 帧为准（onopen 后 rehydrate 期间连接静默）。
   */
  wake(): void {
    if (this.disposed) return;
    this.evicted = false;
    this.reconnectAttempt = 0;
    this.connect();
  }

  /** 关闭连接并清理资源，不再重连。 */
  dispose(): void {
    this.disposed = true;
    this.stopHeartbeat();
    this.teardown();
    this.opts.onStatus('closed');
  }

  get readyState(): number {
    return this.ws?.readyState ?? WebSocket.CLOSED;
  }
}
