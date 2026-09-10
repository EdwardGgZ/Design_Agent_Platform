// 用户身份管理（参考 ppt_agent）。
//
// GUIP 用户身份（内网环境）：
// - GuipAPI.xc2.js 注入 window.globalInfo() / window.getGuwpToken()
// - main.tsx 启动时调用 initGuipUser() 解析用户信息
// - 写入 authStore 供全局使用
//
// 外网 / 本地开发（无 GUIP SDK）：
// - 从 URL 参数 ?User=xxx 读取用户标识（优先级高于 GUIP：带参数即以该身份进入）
// - 拿不到身份不再降级 "local-dev"：空身份由入口阻断（见 main.tsx）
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
    /** 机构号（内网 GUIP 下发，字段名对齐 ppt_agent）。 */
    bbosOrgCode?: string;
    /** 分行号（内网 GUIP 下发）。 */
    bbosBranchCode?: string;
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
  /** 机构号（内网 GUIP 下发）。 */
  bbosOrgCode: string;
  /** 分行号（内网 GUIP 下发）。 */
  bbosBranchCode: string;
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
    bbosOrgCode: u?.bbosOrgCode ?? '',
    bbosBranchCode: u?.bbosBranchCode ?? '',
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
  /** 写入 GUIP 用户信息（persist 自动落盘，覆盖本机旧身份）。 */
  setGuipUser: (user: GuipUserInfo) => void;
  /** 清除本机身份（清 localStorage 并置空 store）：换人 / 身份串号时手动兜底。 */
  clearGuipUser: () => void;
  markGuipReady: () => void;
}

export const useAuthStore = create<AuthState>()(
  persist(
    (set) => ({
      guipUser: null,
      guipReady: false,
      setGuipUser: (user) => set({ guipUser: user }),
      // 置空即写盘：persist 会把空身份落盘，本机残留的旧身份随之清除
      clearGuipUser: () => set({ guipUser: null }),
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

/**
 * 从 GUIP 平台获取 globalInfo（探测顺序对齐 ppt_agent）：promise.globalInfo()
 * 优先 —— 内网部分 SDK 版本的同步 globalInfo() 会返回空对象，异步接口才携带
 * 完整数据；同步 globalInfo() 仅作兜底（要求 userInfo 非空才采纳，带超时）。
 */
async function fetchGuipInfo(): Promise<GuipGlobalInfo | null> {
  if (typeof window.promise?.globalInfo === 'function') {
    try {
      const timeout = new Promise<never>((_, reject) =>
        setTimeout(() => reject(new Error('GUIP promise.globalInfo() 超时')), GUIP_ASYNC_TIMEOUT_MS),
      );
      const info = await Promise.race([window.promise.globalInfo(), timeout]);
      if (info?.userInfo) return info;
      console.warn('[GUIP] promise.globalInfo() 未返回 userInfo，尝试同步 globalInfo()');
    } catch {
      console.warn('[GUIP] promise.globalInfo() 不可用或超时，尝试同步 globalInfo()');
    }
  }
  if (typeof window.globalInfo === 'function') {
    try {
      const info = window.globalInfo();
      if (info?.userInfo && Object.keys(info.userInfo).length > 0) return info;
      console.warn('[GUIP] 同步 globalInfo() 返回空 userInfo');
    } catch {
      console.warn('[GUIP] globalInfo() 调用失败');
    }
  }
  return null;
}

/**
 * 引导初始化：解析用户身份并写入 store（persist 自动落盘 localStorage）。
 * 优先级：URL ?User=xxx > GUIP 实时信息 > localStorage 持久化。
 *
 * 不再降级 'local-dev'：三个来源都拿不到就是没有身份（loginName 为空），
 * 由 main.tsx 阻断挂载、请求不带身份头（后端 401）。宁可拒绝服务，也不
 * 用假身份建会话造成数据归属错乱。
 *
 * 覆盖语义：只要解析出身份就 setGuipUser 覆盖写盘——本机残留的旧身份
 * （换人 / 换账号 / 旧的错误 GUIP 数据）会被立即顶掉，不会一直留着。
 */
export async function initGuipUser(): Promise<void> {
  const { setGuipUser, markGuipReady, guipUser: persisted } = useAuthStore.getState();

  // 1. URL ?User=xxx 最高优先级：显式指定即直接以该身份进入（不等 GUIP，
  //    省掉 1.5s 探测、首屏更快），并覆盖 localStorage 清掉本机残留身份。
  const urlUser = parseUrlUser();
  if (urlUser) {
    const user: GuipUserInfo = {
      ...extractUserInfo(null),
      loginName: urlUser,
      userName: urlUser,
    };
    setGuipUser(user);
    markGuipReady();
    logIdentity('URL ?User=', user);
    return;
  }

  // 2. GUIP 实时信息（内网环境权威来源）
  const base = extractUserInfo(await fetchGuipInfo());

  // 3. GUIP 未返回 → 复用 localStorage 持久化的用户（刷新后身份不丢失）
  if (!base.loginName && persisted?.loginName) {
    base.loginName = persisted.loginName;
    base.userName = persisted.userName || persisted.loginName;
    base.userCode = persisted.userCode;
    base.userId = persisted.userId;
    base.linkedOrgName = persisted.linkedOrgName;
    base.linkedOrgId = persisted.linkedOrgId;
    base.bbosOrgCode = persisted.bbosOrgCode;
    base.bbosBranchCode = persisted.bbosBranchCode;
  }

  // 4. 三个来源都没有 → 写入空身份（同时清掉持久化残留），由入口阻断
  const user: GuipUserInfo = { ...base };
  setGuipUser(user);
  markGuipReady();
  logIdentity(user.loginName ? 'GUIP' : '无身份', user);
}

/** 诊断日志（对齐 ppt_agent）：字段名与内网 GUIP 下发一致，便于排查身份问题。 */
function logIdentity(source: string, user: GuipUserInfo): void {
  console.log(`[User] initialized (${source}):`, user.loginName || '（空）');
  console.log('  userId             :', user.userId || '（空）');
  console.log('  userCode (柜员号)   :', user.userCode || '（空）');
  console.log('  userName (姓名)    :', user.userName || '（空）');
  console.log('  loginName (登录名) :', user.loginName || '（空）');
  console.log('  linkedOrgName (机构):', user.linkedOrgName || '（空）');
  console.log('  bbosOrgCode (机构号):', user.bbosOrgCode || '（空）');
  console.log('  bbosBranchCode (分行号):', user.bbosBranchCode || '（空）');
}
