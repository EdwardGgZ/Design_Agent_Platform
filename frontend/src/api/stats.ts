// 分模块使用统计 API：模块访问埋点（fire-and-forget）与聚合读取。

import { api } from './client';
import { API_BASE_PATH } from '../utils/constants';
import type { ModuleStatsOverview } from '../types/api';

/** 上报一次模块访问（进入模块埋点）：失败由调用方静默处理，不阻塞导航。 */
export async function recordModuleAccess(sessionType: string): Promise<void> {
  await api.post(`${API_BASE_PATH}/v1/stats/module-access`, {
    json: { session_type: sessionType },
  });
}

/** 分模块使用统计：访问数 / 会话数 / 对话轮数（累计口径，软删除不扣除）。 */
export async function getModuleStatsOverview(): Promise<ModuleStatsOverview> {
  return api.get(`${API_BASE_PATH}/v1/stats/overview`).json<ModuleStatsOverview>();
}
