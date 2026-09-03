"""/healthz 和 /readyz 端点（镜像 service/app/routers/health.py）。

- ``/healthz``: 轻量级存活探针，服务存活期间始终返回 200。
- ``/readyz``: 聚合 DB/进程池余量；降级时返回 503。
"""

from __future__ import annotations

import time
from pathlib import Path

from fastapi import APIRouter, Depends, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import engine as db_engine, get_db
from app.schemas import HealthResponse, ReadyResponse
from app.session.supervisor import get_supervisor

router = APIRouter(tags=["health"])


def _service_version() -> str:
    """服务版本号，唯一数据源 = pyproject.toml [project].version。

    从挂载的源码树中读取（wheel 未安装在镜像内），因此版本号
    变更无需重新构建。失败时静默回退为 "unknown"，不影响存活探针。
    """
    try:
        import tomllib

        pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
        with pyproject.open("rb") as f:
            return str(tomllib.load(f)["project"]["version"])
    except Exception:
        return "unknown"


_SERVICE_VERSION = _service_version()

# F10: 缓存依赖探针结果一段短时间，避免频繁的存活/就绪轮询
# （k8s/compose 通常 1-2s）每次命中都打开新的 DB 连接。
# 单线程 asyncio，普通 dict 不加锁即可；过期时偶发并发双探针无实际影响。
# 语义和响应体不变（healthz 保持 200）。
_PROBE_TTL_SECONDS = 5.0
_probe_cache: dict[str, tuple[float, bool]] = {}


async def _cached_probe(name: str, probe) -> bool:
    now = time.monotonic()
    cached = _probe_cache.get(name)
    if cached is not None and (now - cached[0]) < _PROBE_TTL_SECONDS:
        return cached[1]
    ok = await probe()
    _probe_cache[name] = (time.monotonic(), ok)
    return ok


async def _db_ok() -> bool:
    async def _probe() -> bool:
        try:
            async with db_engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    return await _cached_probe("db", _probe)


@router.get("/healthz", response_model=HealthResponse)
async def health_check() -> HealthResponse:
    """存活探针 —— 始终返回 200；依赖状态在响应体中报告。"""
    db_status = "ok" if await _db_ok() else "error"
    overall = "ok" if db_status == "ok" else "degraded"
    return HealthResponse(
        status=overall,
        db=db_status,
        version=_SERVICE_VERSION,
        openharness_bin=settings.session_container_oh_bin,
        runtime=settings.session_runtime,
    )


@router.get("/readyz", response_model=ReadyResponse)
async def ready_check(response: Response, db: AsyncSession = Depends(get_db)) -> ReadyResponse:
    """就绪探针 —— DB 不可用或进程池饱和时返回 503。"""
    db_ok = await _db_ok()
    sup = get_supervisor()
    headroom = sup.capacity - sup.live_count()

    if not db_ok or headroom <= 0:
        response.status_code = 503

    return ReadyResponse(
        status="ok" if (db_ok and headroom > 0) else "degraded",
        db="ok" if db_ok else "error",
        live_sessions=sup.live_count(),
        capacity=sup.capacity,
    )
