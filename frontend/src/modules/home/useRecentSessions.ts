// 主页「继续上次」：取当前用户最近创建的会话（跨能力域）。
//
// 关键约束：**禁止写入 useSessionStore**。
// `applyListPage(replace)` 会用服务端第一页重建列表（其设计目的正是避免跨模块
// 会话串扰），若把不带 session_type 的结果写入，会把三个模块的会话一次性灌入
// 工作台侧栏，直接制造「会话串」缺陷。因此本 hook 只持有本地 state。
//
// 排序说明：后端按 created_at 倒序返回，此处在前端对返回的少量条目按
// last_active_at 重排 —— 语义为「最近创建的 N 条按活跃度排序」，
// 非「全局最活跃 TopN」（后者需后端支持 order_by 参数）。

import { useEffect, useState } from 'react';
import { listSessions } from '../../api/sessions';
import { getAgentBySessionType } from '../../platform/registry';
import type { SessionSummary } from '../../types/api';

/** 展示条数。 */
const LIMIT = 3;

export interface RecentSessionsResult {
  items: SessionSummary[];
  loading: boolean;
}

export function useRecentSessions(): RecentSessionsResult {
  const [items, setItems] = useState<SessionSummary[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    // 不传 session_type → 跨能力域；失败静默（主页其余部分照常渲染）
    listSessions({ limit: LIMIT })
      .then((resp) => {
        if (cancelled) return;
        const mapped = resp.items
          // 未知/已下线能力域的会话不展示（无法映射回路由）
          .filter((item) => getAgentBySessionType(item.session_type) !== undefined)
          .sort((a, b) => +new Date(b.last_active_at) - +new Date(a.last_active_at));
        setItems(mapped);
      })
      .catch(() => {
        if (!cancelled) setItems([]);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return { items, loading };
}
