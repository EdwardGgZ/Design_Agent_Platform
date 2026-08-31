"""会话槽位准入与排队管理 —— 一会话一容器的单点入口。

ContainerPool.acquire(login_name, sid) → BackendRuntime 封装了四级准入流程：

  1. 租户并发配额检查 → LoginQuotaExceeded（HTTP 429）
  2. 节点剩余容量（< max_live_sessions）→ 直接准入
  3. 淘汰最久空闲 IDLE 会话腾出槽位
  4. 有界 FIFO 等待队列（pool_queue_size / pool_queue_timeout）
     队满或超时 → 503 + Retry-After；队列大小=0 时回退到快速失败模式

release(sid) 释放槽位并直接交给队首（严格 FIFO，无惊群效应）。

并发安全：每个 check-and-claim 临界区均为纯同步块（无 await），
在单线程事件循环中天然原子，无需锁。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from app.config import settings
from app.observability.metrics import (
    POOL_BACKENDS_LIVE,
    POOL_EVICTIONS,
    POOL_QUEUE_DEPTH,
    POOL_QUEUE_WAIT,
    POOL_REJECTED,
)
from app.plugins.registry import resolve_skill_names
from app.runtime.factory import BackendRuntime, make_backend

# 延迟导入预暖池（非预暖池模式不引入 Docker 依赖）
async def _get_warm_pool():
    """复用 manager 全局单例（服务启动时已 initialize，避免重复创建容器）。"""
    from app.pool.manager import get_warm_pool

    return await get_warm_pool()


log = logging.getLogger(__name__)

# 满负载时每轮最多尝试驱逐次数（腾出的槽可能被队首拿走）
_EVICT_ATTEMPTS = 3


class CapacityFullError(Exception):
    """节点实时会话容量耗尽且无可驱逐会话 → HTTP 503。"""


class PoolAdmissionError(Exception):
    """准入拒绝基类（含原因 + 可选 Retry-After）。"""

    reason: str = "queue_full"

    def __init__(self, message: str, *, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class LoginQuotaExceeded(PoolAdmissionError):
    """用户并发数超限 → 429。"""
    reason = "tenant_quota"


class QueueFullError(PoolAdmissionError):
    """FIFO 队列已满 → 503 + Retry-After。"""
    reason = "queue_full"


class QueueTimeoutError(PoolAdmissionError):
    """排队等待超时 → 503 + Retry-After。"""
    reason = "queue_timeout"


@dataclass(eq=False)  # identity 比较：deque.remove 需要精确删除该 waiter
class _Waiter:
    login_name: str
    sid: str
    future: asyncio.Future[None]


class ContainerPool:
    """槽位计数 + 准入控制（支持进程模式和预暖池模式）。"""

    def __init__(
        self,
        *,
        evict_one: Callable[[], Awaitable[bool]] | None = None,
        evict_login_name_idle: Callable[[str], Awaitable[bool]] | None = None,
    ) -> None:
        # sid → login_name，每个活跃后端占一个槽位
        self._slots: dict[str, str] = {}
        self._queue: deque[_Waiter] = deque()
        self._evict_one = evict_one
        self._evict_login_name_idle = evict_login_name_idle

    # ── 查询 ────────────────────────────────────────────────────────────

    def live_count(self) -> int:
        return len(self._slots)

    def queue_depth(self) -> int:
        return len(self._queue)

    def holds(self, sid: Any) -> bool:
        return str(sid) in self._slots

    def reset(self) -> None:
        """清除所有槽位和队列状态（测试辅助）。"""
        self._slots.clear()
        for w in self._queue:
            if not w.future.done():
                w.future.cancel()
        self._queue.clear()

    def login_name_slot_count(self, login_name: str) -> int:
        return sum(1 for t in self._slots.values() if t == login_name)

    def _login_name_queue_count(self, login_name: str) -> int:
        return sum(
            1 for w in self._queue
            if w.login_name == login_name and not w.future.cancelled()
        )

    # ── acquire / release ───────────────────────────────────────────────

    async def acquire(
        self, login_name: str, sid: Any, **backend_kwargs: Any
    ) -> BackendRuntime:
        """准入 sid 到活跃槽位，返回未启动的 backend。

        backend_kwargs 转发到运行时工厂（cwd / permission_mode / session_id /
        extra_args / env_overrides / session_type）。

        可能抛出：LoginQuotaExceeded、QueueFullError、QueueTimeoutError、
        CapacityFullError（队列关闭时）。
        """
        sid = str(sid)
        for attempt in range(_EVICT_ATTEMPTS):
            try:
                claimed = self._try_claim(login_name, sid)
            except LoginQuotaExceeded:
                if attempt == _EVICT_ATTEMPTS - 1 or self._evict_login_name_idle is None:
                    raise
                if not await self._evict_login_name_idle(login_name):
                    raise
                POOL_EVICTIONS.inc()
                continue
            if claimed:
                if settings.session_runtime == "warm_pool":
                    return await self._acquire_warm_pool(login_name, sid, backend_kwargs)
                return self._build(login_name, sid, backend_kwargs)
            if self._evict_one is None:
                break
            if not await self._evict_one():
                break
            POOL_EVICTIONS.inc()

        # 阶段 4：有界 FIFO 等待队列
        if settings.pool_queue_size <= 0:
            POOL_REJECTED.labels(reason="queue_full").inc()
            raise CapacityFullError("容量已满且无可驱逐的闲置会话")
        if len(self._queue) >= settings.pool_queue_size:
            POOL_REJECTED.labels(reason="queue_full").inc()
            raise QueueFullError(
                "准入队列已满",
                retry_after=max(1, int(settings.pool_queue_timeout)),
            )
        if self._login_name_queue_count(login_name) >= settings.tenant_max_concurrent:
            POOL_REJECTED.labels(reason="tenant_quota").inc()
            raise LoginQuotaExceeded("并发会话配额超限")

        waiter = _Waiter(
            login_name=login_name,
            sid=sid,
            future=asyncio.get_running_loop().create_future(),
        )
        self._queue.append(waiter)
        POOL_QUEUE_DEPTH.inc()
        start = time.monotonic()
        try:
            await asyncio.wait_for(waiter.future, timeout=settings.pool_queue_timeout)
        except asyncio.TimeoutError:
            self._drop_waiter(waiter)
            POOL_QUEUE_WAIT.observe(time.monotonic() - start)
            POOL_REJECTED.labels(reason="queue_timeout").inc()
            raise QueueTimeoutError(
                "等待活跃槽位超时",
                retry_after=max(1, int(settings.pool_queue_timeout)),
            )
        except asyncio.CancelledError:
            if waiter.future.done() and not waiter.future.cancelled():
                self._free_slot(sid)
            else:
                self._drop_waiter(waiter)
            raise
        POOL_QUEUE_WAIT.observe(time.monotonic() - start)
        if settings.session_runtime == "warm_pool":
            return await self._acquire_warm_pool(login_name, sid, backend_kwargs)
        return self._build(login_name, sid, backend_kwargs)

    async def release(self, sid: Any) -> None:
        """释放 sid 槽位；空出的槽交给队首。"""
        self._free_slot(str(sid))

    async def release_warm_pool(self, sid: str, warm_pool_index: int) -> None:
        """释放预暖池容器（存档到 MinIO → 重置容器）。"""
        wp = await _get_warm_pool()
        await wp.release(warm_pool_index)
        self._free_slot(sid)

    async def _acquire_warm_pool(
        self, login_name: str, sid: str, backend_kwargs: dict[str, Any]
    ) -> BackendRuntime:
        """从预暖池获取容器并返回 WarmPoolBackend。"""
        wp = await _get_warm_pool()
        session_type = backend_kwargs.pop("session_type", "unknown")
        env_overrides = backend_kwargs.get("env_overrides")
        extra_args = backend_kwargs.get("extra_args")
        # H4：容器内 OH_SESSION_ID / MinIO 存档 key 与 create 路径一致——
        # 优先使用 supervisor 传入的 derive session_id，缺失时才回退路由 sid。
        session_id = backend_kwargs.get("session_id") or sid
        # 技能清单：backend 侧按 session_type 解析，随 acquire 在 /activate
        # （启动 oh）之前注入容器技能目录（oh 启动即扫描技能，激活后再注入
        # 会竞态导致首轮无技能）。
        skill_names = resolve_skill_names(session_type)
        try:
            warm_slot = await wp.acquire(
                session_id=session_id,
                tenant_id=login_name,
                session_type=session_type,
                extra_args=extra_args,
                env_vars=env_overrides,
                skill_names=skill_names,
            )
        except BaseException:
            # 槽位已在本方法入口（或队列授予时）占上 —— warm pool 获取
            # 失败（超时/取消）必须归还，否则幽灵会话永久吃掉
            # max_live_sessions（首次准入与队列授予两条路径共用此兜底）。
            self._free_slot(sid)
            raise
        try:
            from app.pool.bridge import WarmPoolBackend

            # 槽位索引由 WarmPoolBackend 正式属性承载（warm_pool_index），
            # 供 supervisor 归还链使用（H1）。
            return WarmPoolBackend(slot=warm_slot)
        except Exception:
            await wp.release(warm_slot.index)
            self._free_slot(sid)
            raise

    # ── 内部方法（均无 await → 事件循环原子操作）──────────────────────

    def _try_claim(self, login_name: str, sid: str) -> bool:
        """阶段 1-2：配额检查 + 容量抢注（原子操作）。"""
        self._grant_from_queue()
        if sid in self._slots:
            log.warning("pool: sid %s 已占用槽位，保留原槽", sid)
            return True
        if self.login_name_slot_count(login_name) >= settings.tenant_max_concurrent:
            POOL_REJECTED.labels(reason="tenant_quota").inc()
            raise LoginQuotaExceeded("并发会话配额超限")
        if len(self._slots) < settings.max_live_sessions:
            self._slots[sid] = login_name
            POOL_BACKENDS_LIVE.inc()
            return True
        return False

    def _build(
        self, login_name: str, sid: str, backend_kwargs: dict[str, Any]
    ) -> BackendRuntime:
        """构建 backend（不启动）；失败时归还槽位。"""
        try:
            # session_type 解析为技能注入清单（backend 侧 put_archive 在
            # 容器 start() 之前注入，见 app/runtime/container.py）。
            session_type = backend_kwargs.pop("session_type", None)
            skill_names = resolve_skill_names(session_type) if session_type else None
            # env_overrides 仅由 warm_pool 消费（经 /activate 注入容器
            # env_vars）；一次性容器模式从 backend 自身 environ 派生环境。
            backend_kwargs.pop("env_overrides", None)
            return make_backend(
                sid=sid, login_name=login_name,
                skill_names=skill_names, **backend_kwargs,
            )
        except BaseException:
            self._free_slot(sid)
            raise

    def _free_slot(self, sid: str) -> None:
        if self._slots.pop(sid, None) is None:
            return
        POOL_BACKENDS_LIVE.dec()
        self._grant_from_queue()

    def _grant_from_queue(self) -> None:
        """将空闲容量交给队首（严格 FIFO，跳过已取消 waiter）。"""
        while self._queue and len(self._slots) < settings.max_live_sessions:
            waiter = self._queue.popleft()
            POOL_QUEUE_DEPTH.dec()
            if waiter.future.cancelled() or waiter.future.done():
                continue
            self._slots[waiter.sid] = waiter.login_name
            POOL_BACKENDS_LIVE.inc()
            waiter.future.set_result(None)

    def _drop_waiter(self, waiter: _Waiter) -> None:
        try:
            self._queue.remove(waiter)
            POOL_QUEUE_DEPTH.dec()
        except ValueError:
            pass  # 已被 _grant_from_queue 弹出
