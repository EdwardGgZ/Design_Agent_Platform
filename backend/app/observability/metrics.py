"""会话服务的 Prometheus 指标采集。

暴露会话级别的仪表盘指标（活跃会话数、进行中对话轮次）以及 ``/metrics`` 采集端点。
镜像 ``service/app/observability/metrics.py``。
"""

from __future__ import annotations

import time
from contextlib import contextmanager

from fastapi import APIRouter, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

SESSIONS_LIVE = Gauge(
    "oh_session_live",
    "当前节点上活跃的 oh --backend-only 子进程数量。",
)

TURNS_INFLIGHT = Gauge(
    "oh_session_turns_inflight",
    "当前节点上正在流式输出的对话轮次数量。",
)

TURN_DURATION = Histogram(
    "oh_session_turn_duration_seconds",
    "单轮对话的墙上时钟耗时，单位为秒。",
    buckets=(1, 5, 15, 30, 60, 120, 300, 600, 900),
)

TENANT_SYNC_FAILURES = Counter(
    "oh_tenant_sync_failures_total",
    "耗尽了重试次数的租户 stage-in/stage-out 镜像操作次数。",
    labelnames=("direction",),  # "in" | "out"
)

WORKSPACE_SYNC_FAILURES = Counter(
    "oh_workspace_sync_failures_total",
    "耗尽了重试次数的工作空间归档 stage-in/stage-out 轮次。",
    labelnames=("direction",),  # "in" | "out"
)

# ── 池调度指标（WS-D，spec session-pool-scheduling）───────────────────────

POOL_BACKENDS_LIVE = Gauge(
    "oh_pool_backends_live",
    "当前节点上池内所占用的活跃后端槽位数。",
)

POOL_QUEUE_DEPTH = Gauge(
    "oh_pool_queue_depth",
    "当前正在池准入队列中等待的请求数量。",
)

POOL_QUEUE_WAIT = Histogram(
    "oh_pool_queue_wait_seconds",
    "在池准入队列中等待的时间，单位为秒。",
    buckets=(0.1, 0.5, 1, 2, 5, 10, 15, 30, 60),
)

POOL_EVICTIONS = Counter(
    "oh_pool_evictions_total",
    "被池驱逐至 COLD 状态以释放活跃槽位的会话数量。",
)

POOL_REJECTED = Counter(
    "oh_pool_admission_rejected_total",
    "被池拒绝的准入请求数量，按原因分类。",
    labelnames=("reason",),  # tenant_quota | queue_full | queue_timeout
)

# Change 2：后端启动（C3）/ 恢复（C4）失败时向客户端暴露的指标。
SESSION_BACKEND_FAILURES = Counter(
    "oh_session_backend_failures_total",
    "向客户端暴露的后端启动或恢复失败次数（change 2）。",
    labelnames=("code",),  # BACKEND_START_FAILED | RECOVERY_FAILED
)

SESSION_CREATE_DURATION = Histogram(
    "oh_session_create_duration_seconds",
    "端到端会话创建耗时（从准入到后端就绪），单位为秒。"
    "冷启动 P95 值作为 Variant A 预热池的触发依据。",
    buckets=(0.5, 1, 2, 5, 10, 20, 30, 60, 120),
)


@contextmanager
def track_turn():
    TURNS_INFLIGHT.inc()
    start = time.monotonic()
    try:
        yield
    finally:
        TURNS_INFLIGHT.dec()
        TURN_DURATION.observe(time.monotonic() - start)


metrics_router = APIRouter(tags=["metrics"])


@metrics_router.get("/metrics")
async def metrics() -> Response:
    body = generate_latest()
    return Response(content=body, media_type=CONTENT_TYPE_LATEST)
