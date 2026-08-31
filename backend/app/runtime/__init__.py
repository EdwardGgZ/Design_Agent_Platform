"""后端运行时层 —— oh 会话的多种运行模式抽象。

子模块:
  factory.py   : BackendRuntime 协议 + make_backend 工厂 + 公共符号
  container.py : OhBackendContainer —— 一次性 Docker 容器模式

运行时有两种模式：warm_pool（默认，admission 直接构造 WarmPoolBackend，
不经工厂）与一次性容器（工厂构建）。两种后端运行时共享相同的文件系统
路径（/workspaces/{sid}/），因此 COLD 会话可在不同运行时模式间恢复（D3）。
"""

from app.runtime.factory import (
    BackendRuntime,
    make_backend,
    BackendProcessError,
    BACKEND_START_FAILED_CODE,
    derive_session_id,
)
from app.runtime.container import OhBackendContainer, reclaim_orphan_containers

__all__ = [
    "BackendRuntime",
    "make_backend",
    "BackendProcessError",
    "BACKEND_START_FAILED_CODE",
    "derive_session_id",
    "OhBackendContainer",
    "reclaim_orphan_containers",
]
