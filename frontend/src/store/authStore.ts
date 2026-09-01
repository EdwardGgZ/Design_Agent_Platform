// 用户身份管理（参考 ppt_agent）。
//
// GUIP 用户身份（内网环境）：
// - GuipAPI.xc2.js 注入 window.globalInfo() / window.getGuwpToken()
// - main.tsx 启动时调用 initGuipUser() 解析用户信息
// - 写入 authStore 供全局使用
//
// 外网 / 本地开发（无 GUIP SDK）：
// - 从 URL 参数 ?User=xxx 读取用户标识
// - 降级默认值 "local-dev"
//
// guwpToken 不传递到后端（它不是固定的，后端不需要它）。
//
// 持久化（参考 ppt_agent 的 localStorage 方案）：
// - guipUser 通过 zustand persist 写入 localStorage（AUTH_PERSIST_KEY）
// - 刷新/冷启动后 store 创建时即同步水合，身份不丢失，无需等 GUIP SDK 重新注入
// - guipReady 不持久化（每次启动由 initGuipUser 重新置位，保持建连门控语义）

import { create } from 'zustand';
import { createJSONStorage, persist } from 'zustand/middleware';

/** GUIP 平台注入的全局方法（内网环境由 GuipAPI.xc2.js 提供）。 */
declare global {
  interface Window {
    getGuwpToken?: () => string;
    getGuipToken?: () => string;
    getGuipToken2?: () => string;
    globalInfo?: () => GuipGlobalInfo;
    promise?: {
      globalInfo?: () => Promise<GuipGlobalInfo>;
    };
  }
}

export interface GuipGlobalInfo {
  userInfo?: {
    userId?: number;
    userCode?: string;
    userName?: string;
    loginName?: string;
    linkedOrgName?: string;
    linkedOrgId?: number;
    [key: string]: unknown;
  };
}

export interface GuipUserInfo {
  userId: number;
  userCode: string;
  userName: string;
  loginName: string;
  linkedOrgName: string;
  linkedOrgId: number;
  /** 头像图片地址；GUIP 未下发时为空串，UI 回退为文字徽标「用户」。 */
  avatarUrl: string;
}

/** 头像字段候选键：各 GUIP 版本下发字段名不一，逐个探测取首个字符串值。 */
const AVATAR_KEYS = ['avatarUrl', 'avatar', 'photo', 'photoUrl', 'headImg', 'headIcon'] as const;

/** 从 GUIP globalInfo 或降级默认值提取用户信息。 */
export function extractUserInfo(info: GuipGlobalInfo | null | undefined): Omit<GuipUserInfo, never> {
  const u = info?.userInfo;
  let avatarUrl = '';
  if (u) {
    for (const key of AVATAR_KEYS) {
      const v = u[key];
      if (typeof v === 'string' && v.trim()) {
        avatarUrl = v;
        break;
      }
    }
  }
  return {
    userId: u?.userId ?? 0,
    userCode: u?.userCode ?? '',
    userName: u?.userName ?? '',
    loginName: u?.loginName ?? '',
    linkedOrgName: u?.linkedOrgName ?? '',
    linkedOrgId: u?.linkedOrgId ?? 0,
    avatarUrl,
  };
}

/** localStorage 持久化键名。 */
export const AUTH_PERSIST_KEY = 'design-agent-auth';

/** GUIP 异步 globalInfo() 超时（ms），避免阻塞首屏渲染。 */
const GUIP_ASYNC_TIMEOUT_MS = 1500;

/** 从 URL 参数读取用户标识（外网/dev 降级方案，参考 ppt_agent）。 */
function parseUrlUser(): string | null {
  try {
    const params = new URLSearchParams(window.location.search);
    return params.get('User') || params.get('user');
  } catch {
    return null;
  }
}

interface AuthState {
  /** GUIP 用户身份（内网环境由 GuipAPI.xc2.js 注入，localStorage 持久化）。 */
  guipUser: GuipUserInfo | null;
  /** GUIP 初始化是否已完成。 */
  guipReady: boolean;
  /** 写入 GUIP 用户信息。 */
  setGuipUser: (user: GuipUserInfo) => void;
  markGuipReady: () => void;
}

export const useAuthStore = create<AuthState>()(
  persist(
    (set) => ({
      guipUser: null,
      guipReady: false,
      setGuipUser: (user) => set({ guipUser: user }),
      markGuipReady: () => set({ guipReady: true }),
    }),
    {
      name: AUTH_PERSIST_KEY,
      storage: createJSONStorage(() => localStorage),
      // 仅持久化用户身份；guipReady 每次启动由 initGuipUser 重新置位
      partialize: (state) => ({ guipUser: state.guipUser }),
    },
  ),
);

/** 从 GUIP 平台获取 globalInfo：同步优先，异步 promise.globalInfo() 兜底（带超时）。 */
async function fetchGuipInfo(): Promise<GuipGlobalInfo | null> {
  if (typeof window.globalInfo === 'function') {
    try {
      return window.globalInfo();
    } catch {
      console.warn('[GUIP] globalInfo() 调用失败，尝试异步 promise');
    }
  }
  if (typeof window.promise?.globalInfo === 'function') {
    try {
      const timeout = new Promise<never>((_, reject) =>
        setTimeout(() => reject(new Error('GUIP promise.globalInfo() 超时')), GUIP_ASYNC_TIMEOUT_MS),
      );
      return await Promise.race([window.promise.globalInfo(), timeout]);
    } catch {
      console.warn('[GUIP] promise.globalInfo() 不可用或超时');
    }
  }
  return null;
}

/**
 * 引导初始化：解析用户身份并写入 store（persist 自动落盘 localStorage）。
 * 优先级：GUIP 实时信息 > URL ?User=xxx > localStorage 持久化 > 默认 'local-dev'。
 * 参考 ppt_agent：mount 前完成身份初始化，避免首帧缺用户信息。
 */
export async function initGuipUser(): Promise<void> {
  const { setGuipUser, markGuipReady, guipUser: persisted } = useAuthStore.getState();

  // 1. GUIP 实时信息（内网环境每次启动仍可获取，最权威）
  const rawInfo = await fetchGuipInfo();
  const base = extractUserInfo(rawInfo);

  // 2. GUIP 未返回 loginName → URL ?User=xxx（外网/dev 显式指定）
  if (!base.loginName) {
    const urlUser = parseUrlUser();
    if (urlUser) {
      base.loginName = urlUser;
      base.userName = urlUser;
    }
  }

  // 3. 仍为空 → 复用 localStorage 持久化的用户（刷新后身份不丢失）
  if (!base.loginName && persisted) {
    base.loginName = persisted.loginName;
    base.userName = persisted.userName || persisted.loginName;
    base.userCode = persisted.userCode;
    base.userId = persisted.userId;
    base.linkedOrgName = persisted.linkedOrgName;
    base.linkedOrgId = persisted.linkedOrgId;
  }

  // 4. 仍然为空 → 最终降级默认值
  if (!base.loginName) {
    base.loginName = 'local-dev';
    base.userName = 'local-dev';
  }

  const user: GuipUserInfo = { ...base };
  setGuipUser(user);
  markGuipReady();

  console.log('[User] initialized:', user.loginName);
}
