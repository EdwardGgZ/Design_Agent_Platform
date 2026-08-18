// 健康检查 API：/design_agent/healthz、/design_agent/readyz（无需 API Key，独立轻量实例）。

import ky from 'ky';
import { API_BASE_PATH } from '../utils/constants';
import type { HealthResponse, ReadyResponse } from '../types/api';

// 健康端点不带认证头（后端 healthz 免认证）；
// 显式拼接 /design_agent 前缀（网关仅接受带前缀请求）
const healthClient = ky.create({ timeout: 5_000, retry: 0 });

export async function fetchHealth(): Promise<HealthResponse> {
  return healthClient.get(`${API_BASE_PATH}/healthz`).json<HealthResponse>();
}

export async function fetchReady(): Promise<ReadyResponse> {
  return healthClient.get(`${API_BASE_PATH}/readyz`).json<ReadyResponse>();
}
