// 历史会话面板（通用工作台）：服务端权威分页 + 新建会话按钮。
// 呈现层不暴露会话 id / 内部状态：列表项仅展示标题（title ?? 新会话）、
// 相对时间与轮次数 + 状态圆点（live 呼吸绿 / cold 空心灰）。
//
// 改版要点（change: redesign-frontend-workspace）：
// - 新增本地检索（作用域为已加载分页）、按 last_active_at 的「今天 / 7 天内 / 更早」分组
// - 列表语义 ul(role=listbox) + button(role=option)，Enter / Space 均可打开
// - 行内「更多操作」Menu：后端无重命名/删除接口，故仅提供「关闭会话」
// - 加载态 Skeleton、空态 EmptyState（区分无数据与搜索无结果）

import { useMemo, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { Plus, RefreshCw, X } from 'lucide-react';
import { ConfirmDialog } from '../../components/Common/ConfirmDialog';
import {
  Badge,
  Button,
  EmptyState,
  IconButton,
  Menu,
  SearchInput,
  Skeleton,
} from '../../components/ui';
import { loadMoreSessions, refreshSessionList } from '../../hooks/useSessionList';
import { useCloseSession } from '../../hooks/useCloseSession';
import { useAuthStore } from '../../store/authStore';
import { getAgentByRoute } from '../../platform/registry';
import { useSessionStore } from '../../store/sessionStore';
import { formatRelativeTime } from '../../utils/format';

/** 列表项展示名：后端未提供标题时回退「新会话」。
 *  仅本组件内部使用（不导出，避免 react-refresh/only-export-components 告警）。 */
function sessionDisplayName(title: string | null | undefined): string {
  return (title ?? '').trim() || '新会话';
}

export interface SessionHistoryProps {
  /** 点击「新建会话」直接创建（无弹窗）；未提供时按钮禁用。 */
  onNewSession?: () => void;
  /** 创建会话进行中（按钮 loading）。 */
  creating?: boolean;
}

/** 会话状态圆点：live 呼吸绿点，其余空心灰点。 */
function StatusDot({ status }: { status: string }) {
  return (
    <span
      className={`history-dot${status === 'live' ? ' live' : ''}`}
      title={status === 'live' ? '进行中' : '已归档'}
      aria-hidden
    />
  );
}

/** 时间分组：今天 / 7 天内 / 更早（按 last_active_at）。 */
function groupOf(iso: string): '今天' | '7 天内' | '更早' {
  const t = +new Date(iso);
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  if (Number.isNaN(t)) return '更早';
  if (t >= startOfToday) return '今天';
  if (t >= startOfToday - 6 * 86_400_000) return '7 天内';
  return '更早';
}

const GROUP_ORDER: ReadonlyArray<'今天' | '7 天内' | '更早'> = ['今天', '7 天内', '更早'];

export function SessionHistory({ onNewSession, creating = false }: SessionHistoryProps) {
  const navigate = useNavigate();
  const location = useLocation();
  const agent = getAgentByRoute(location.pathname);
  const sessions = useSessionStore((s) => s.sessions);
  const order = useSessionStore((s) => s.order);
  const currentId = useSessionStore((s) => s.currentId);
  const loading = useSessionStore((s) => s.loading);
  const loadingMore = useSessionStore((s) => s.loadingMore);
  const hasMore = useSessionStore((s) => s.hasMore);
  const total = useSessionStore((s) => s.total);
  const selectSession = useSessionStore((s) => s.selectSession);
  const loginName = useAuthStore((s) => s.guipUser?.loginName ?? '');
  const { pendingSid, requestClose, confirmClose, cancelClose } = useCloseSession();
  const [keyword, setKeyword] = useState('');

  /** 打开历史会话：选中并同步 URL（/route/:sid），URL 为选中会话唯一真相。 */
  const openSession = (sid: string) => {
    selectSession(sid);
    if (agent) navigate(`${agent.route}/${sid}`);
  };

  // 本域会话（order 理论上仅含本模块，此处再过滤一次杜绝跨模块残影）
  const ownSids = useMemo(
    () => order.filter((sid) => sessions[sid]?.session_type === agent?.sessionType),
    [order, sessions, agent?.sessionType],
  );

  // 本地检索：作用域为已加载分页（后端列表接口不支持关键词，见 design D1）
  const filtered = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    if (!kw) return ownSids;
    return ownSids.filter((sid) =>
      sessionDisplayName(sessions[sid]?.title).toLowerCase().includes(kw),
    );
  }, [ownSids, sessions, keyword]);

  const groups = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const sid of filtered) {
      const label = groupOf(sessions[sid]?.last_active_at ?? '');
      const list = map.get(label) ?? [];
      list.push(sid);
      map.set(label, list);
    }
    return GROUP_ORDER.filter((g) => (map.get(g)?.length ?? 0) > 0).map((g) => ({
      label: g,
      sids: map.get(g) ?? [],
    }));
  }, [filtered, sessions]);

  const empty = !loading && filtered.length === 0;

  return (
    <aside className="panel-history" aria-label="历史会话">
      <div className="panel-history-header">
        <Button
          variant="primary"
          size="md"
          fullWidth
          loading={creating}
          disabled={!onNewSession}
          icon={creating ? undefined : <Plus size={14} />}
          onClick={onNewSession}
        >
          {creating ? '创建中…' : '新建会话'}
        </Button>
        <div className="panel-history-title">
          历史会话
          <IconButton
            label="刷新会话列表"
            icon={<RefreshCw size={13} className={loading ? 'animate-spin' : undefined} />}
            size="sm"
            disabled={loading}
            onClick={() => void refreshSessionList(agent?.sessionType)}
          />
        </div>
        <SearchInput
          size="sm"
          value={keyword}
          ariaLabel="搜索会话"
          placeholder="在已加载会话中搜索"
          onChange={(e) => setKeyword(e.target.value)}
          onClear={() => setKeyword('')}
        />
      </div>

      <div className="panel-history-list">
        {loading && order.length === 0 && (
          <div className="history-skeletons" role="status" aria-label="加载会话列表">
            <Skeleton variant="text" />
            <Skeleton variant="text" />
            <Skeleton variant="text" />
          </div>
        )}

        {empty &&
          (keyword.trim() ? (
            <EmptyState
              compact
              title="未找到匹配会话"
              description="可点击「加载更多」后再试，或切换分类"
              action={
                <Button variant="secondary" size="sm" onClick={() => setKeyword('')}>
                  清除搜索
                </Button>
              }
            />
          ) : (
            <EmptyState
              compact
              title="暂无会话"
              description="点击上方「新建会话」开始创作"
              action={
                onNewSession ? (
                  <Button variant="primary" size="sm" icon={<Plus size={14} />} onClick={onNewSession}>
                    新建会话
                  </Button>
                ) : undefined
              }
            />
          ))}

        {groups.map((group) => (
          <div key={group.label} className="history-group">
            <div className="history-group__label">{group.label}</div>
            <ul className="history-group__list" role="listbox" aria-label={`${group.label}会话`}>
              {group.sids.map((sid) => {
                const session = sessions[sid];
                if (!session) return null;
                const isCurrent = sid === currentId;
                return (
                  <li key={sid} className="history-row" role="presentation">
                    <button
                      type="button"
                      role="option"
                      aria-selected={isCurrent}
                      className={`history-item${isCurrent ? ' active' : ''}`}
                      onClick={() => openSession(sid)}
                    >
                      <span className="history-item-row">
                        <StatusDot status={session.status} />
                        <span className="history-item-title">
                          {sessionDisplayName(session.title)}
                        </span>
                      </span>
                      <span className="history-item-time">
                        {formatRelativeTime(session.last_active_at)} · {session.turn_count} 轮
                      </span>
                    </button>
                    <Menu
                      label={`会话「${sessionDisplayName(session.title)}」的更多操作`}
                      size="sm"
                      items={[
                        {
                          key: 'close',
                          label: '关闭会话',
                          icon: <X size={14} />,
                          danger: true,
                          onSelect: () => requestClose(sid),
                        },
                      ]}
                    />
                  </li>
                );
              })}
            </ul>
          </div>
        ))}

        {hasMore && (
          <button
            type="button"
            onClick={() => void loadMoreSessions(agent?.sessionType)}
            disabled={loadingMore}
            className="history-loadmore"
          >
            {loadingMore ? '加载中…' : '加载更多'}
          </button>
        )}
      </div>

      <div className="panel-history-footer">
        <span className="history-footer-identity" title={loginName}>
          {loginName || '—'}
        </span>
        <Badge tone="neutral" size="sm" title="会话总数">
          共 {total} 个
        </Badge>
      </div>

      <ConfirmDialog
        open={pendingSid !== null}
        title="关闭会话"
        message="确认关闭该会话？关闭后不可再对话，历史消息与文件仍可查看。"
        confirmLabel="关闭会话"
        onConfirm={confirmClose}
        onCancel={cancelClose}
      />
    </aside>
  );
}
