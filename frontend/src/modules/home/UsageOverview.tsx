// 主页「使用概览」：只读复用既有 GET /v1/stats/overview（api/stats.ts）。
// 降级策略：请求失败（401 / 后端未部署 / 网络错误）时整块静默隐藏，
// 不弹 toast、不显示错误占位，绝不阻塞用户进入模块。

import { useEffect, useState } from 'react';
import { getModuleStatsOverview } from '../../api/stats';
import { getAgentBySessionType } from '../../platform/registry';
import type { ModuleStatsOverview } from '../../types/api';
import { Badge, Skeleton } from '../../components/ui';

export function UsageOverview() {
  const [data, setData] = useState<ModuleStatsOverview | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    getModuleStatsOverview()
      .then((resp) => {
        if (!cancelled) setData(resp);
      })
      .catch(() => {
        // 静默：保持 data 为 null → 整块不渲染
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (loading) {
    return (
      <div className="usage-overview" aria-hidden="true">
        <Skeleton variant="rect" height={20} width={120} />
      </div>
    );
  }
  if (!data) return null;

  const totals = data.totals ?? {};
  const items = [
    { label: '进入模块', value: totals.access_count ?? 0 },
    { label: '创建会话', value: totals.session_count ?? 0 },
    { label: '对话轮次', value: totals.turn_count ?? 0 },
  ];

  return (
    <div className="usage-overview">
      <span className="usage-overview__label">使用概览</span>
      {items.map((it) => (
        <span key={it.label} className="usage-overview__item">
          <strong>{it.value}</strong>
          {it.label}
        </span>
      ))}
      <span className="usage-overview__modules">
        {data.modules.map((m) => {
          const agent = getAgentBySessionType(m.session_type);
          return (
            <Badge key={m.key} tone="neutral" size="sm" title={`${m.session_count} 个会话`}>
              {agent?.title ?? m.key} · {m.turn_count} 轮
            </Badge>
          );
        })}
      </span>
    </div>
  );
}
