// ky HTTP 客户端：GUIP 用户身份自动注入 + 统一错误拦截。
// API Key 认证已移除——用户身份由前端 GUIP SDK 或 URL ?User=xxx 提供。
// 403 → 配额 fatal 横幅 / 权限错误提示；
// 429 → 限流横幅（含 Retry-After 等待时间；创建会话由模块页 mapCreateError 就地提示）；
// 503 → 容量已满横幅（创建会话同样抑制，就地提示）。

import ky from 'ky';
import { useAuthStore } from '../store/authStore';
import { useUiStore } from '../store/uiStore';
import type { ApiErrorBody } from '../types/api';
import { CONCURRENCY_BUSY_MESSAGE } from '../utils/constants';

// 入口前缀说明：生产网关仅接受 /design_agent/* 请求（nginx/gateway.conf 剥离前缀后转发）。
// 不使用 ky 的 prefixUrl——它只做字符串拼接，会把测试传入的绝对 URL 破坏；
// 各 API 模块统一在路径字面量中显式拼接 API_BASE_PATH（见 src/api/sessions.ts / health.ts）。
export const api = ky.create({
  timeout: 60_000,
  retry: 0,
  hooks: {
    beforeRequest: [
      (request) => {
        const { guipUser } = useAuthStore.getState();
        // GUIP 用户身份头（内网环境真实值；URL ?User=xxx 时为显式指定的登录名）。
        // 无身份时不带该头：由后端直接 401 拒绝 —— 宁可拒绝服务，也不用
        // 假身份建会话造成数据归属错乱。
        //
        // 只放 loginName：请求头值按规范只能是 ISO-8859-1（单字节），
        // 中文姓名 / 机构名 set 进 Headers 会被 Chromium 直接拒绝
        // （"String contains non ISO-8859-1 code point"），异常从
        // beforeRequest 抛出后请求根本发不出去（会话列表拉不到、页面空白）。
        // 这两个中文身份字段改随「创建会话」的 JSON body 传递
        // （SessionCreateRequest.user_name / linked_org_name）。
        const loginName = guipUser?.loginName;
        if (loginName) request.headers.set('X-User-Login-Name', loginName);
      },
    ],
    afterResponse: [
      async (request, _options, response) => {
        const { showBanner } = useUiStore.getState();
        if (response.status === 403) {
          // 配额耗尽（detail.code）→ 不可关闭 fatal 横幅；其余 403 走普通错误提示
          const detail = await readErrorDetail(response);
          if (typeof detail === 'object' && detail?.code === 'daily_quota_exceeded') {
            showBanner('fatal', '今日会话配额已用完，请明天再试', false);
          } else {
            showBanner('error', detailText(detail) ?? '无权访问该资源');
          }
        } else if (response.status === 429) {
          // 创建会话的 429（并发超限）由模块页就地提示，抑制全局横幅
          if (!isCreateSessionRequest(request)) {
            const waitS = parseRetryAfter(response.headers.get('Retry-After'));
            showBanner(
              'warning',
              waitS !== null
                ? `请求过于频繁，请约 ${waitS} 秒后重试`
                : '请求过于频繁，请稍后再试',
            );
          }
        } else if (response.status === 503) {
          // 创建会话的 503（容量满）由模块页就地提示，抑制全局 fatal 横幅
          if (!isCreateSessionRequest(request)) {
            showBanner('fatal', '服务暂不可用，节点容量已满', false);
          }
        }
        return response;
      },
    ],
  },
});

/** 创建会话请求（POST /v1/sessions）：429/503 由模块页 mapCreateError 就地处理。
 *  注意带前缀后 pathname 为 /design_agent/v1/sessions，用 endsWith 兼容两种形态。 */
function isCreateSessionRequest(request: Request): boolean {
  try {
    return request.method === 'POST' && new URL(request.url).pathname.endsWith('/v1/sessions');
  } catch {
    return false;
  }
}

/** 解析 Retry-After 头（秒数或 HTTP 日期）为等待秒数；无法解析返回 null。 */
export function parseRetryAfter(header: string | null): number | null {
  if (!header) return null;
  if (/^\d+$/.test(header.trim())) return Number.parseInt(header, 10);
  const dateMs = Date.parse(header);
  if (Number.isNaN(dateMs)) return null;
  return Math.max(0, Math.ceil((dateMs - Date.now()) / 1000));
}

/** 从 HTTPError 中取响应状态码（非 HTTP 错误返回 null）。 */
export function errorStatus(error: unknown): number | null {
  if (error && typeof error === 'object' && 'response' in error) {
    return (error as { response: Response }).response.status;
  }
  return null;
}

/** 读取响应体的 detail（纯文本或结构化 { code, message }），非 JSON 返回 null。 */
async function readErrorDetail(response: Response): Promise<ApiErrorBody['detail'] | null> {
  try {
    const body = (await response.clone().json()) as ApiErrorBody;
    return body.detail ?? null;
  } catch {
    return null;
  }
}

/** 把 detail 归一化为可展示文本。 */
function detailText(detail: ApiErrorBody['detail'] | null): string | null {
  if (typeof detail === 'string') return detail;
  if (detail && typeof detail === 'object') return detail.message ?? null;
  return null;
}

/** 从 HTTPError 中提取后端 detail 文本（兼容结构化 detail）。 */
export async function extractErrorDetail(error: unknown): Promise<string | null> {
  if (error && typeof error === 'object' && 'response' in error) {
    const response = (error as { response: Response }).response;
    const text = detailText(await readErrorDetail(response));
    // 后端无 detail 时不给英文「HTTP xxx」，改为中文兜底
    return text ?? `请求失败（状态码 ${response.status}）`;
  }
  // 网络层错误（如 fetch 失败）不给英文 message，给中文兜底
  return error instanceof Error ? `网络请求失败，请检查连接后重试` : null;
}

/** 从 HTTPError 中提取结构化 detail.code（如 daily_quota_exceeded）；无则 null。 */
export async function extractErrorCode(error: unknown): Promise<string | null> {
  if (error && typeof error === 'object' && 'response' in error) {
    const detail = await readErrorDetail((error as { response: Response }).response);
    if (detail && typeof detail === 'object') return detail.code ?? null;
  }
  return null;
}

/** 从 HTTPError 响应中提取 Retry-After 等待秒数；无头/非法/非 HTTP 错误返回 null。 */
export function extractRetryAfter(error: unknown): number | null {
  if (error && typeof error === 'object' && 'response' in error) {
    const response = (error as { response: Response }).response;
    return parseRetryAfter(response.headers.get('Retry-After'));
  }
  return null;
}

/** 创建会话失败的就地提示映射：429 限流/并发、403 配额、503 容量满。 */
export interface CreateErrorState {
  text: string;
  /** 503 容量满时服务端建议的等待秒数（>0 可提示倒计时重试）。 */
  retryAfter: number | null;
}

export async function mapCreateError(error: unknown): Promise<CreateErrorState> {
  const status = errorStatus(error);
  if (status === 429) {
    const detail = (await extractErrorDetail(error)) ?? '';
    // 并发配额与频率限流共用 429，按 detail 区分文案。并发分支与 WS 准入提示
    // 共用同一句话（constants.CONCURRENCY_BUSY_MESSAGE）：同一根因（上一个会话
    // 槽位未归还）不应出现两种措辞。
    return {
      text: /concurrent/i.test(detail) || /并发/i.test(detail)
        ? CONCURRENCY_BUSY_MESSAGE
        : '请求过于频繁，请稍后再试',
      retryAfter: null,
    };
  }
  if (status === 403 && (await extractErrorCode(error)) === 'daily_quota_exceeded') {
    return { text: '今日会话创建次数已用完（UTC 日重置）', retryAfter: null };
  }
  if (status === 503) {
    return { text: '服务容量已满，请稍后再试', retryAfter: extractRetryAfter(error) };
  }
  // 其余错误：展示后端 detail 原文，无则通用兜底
  return { text: (await extractErrorDetail(error)) ?? '创建会话失败，请重试', retryAfter: null };
}
