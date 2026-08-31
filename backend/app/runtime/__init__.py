"""后端运行时层 —— oh 会话的多种运行模式抽象。

子模块:
  base.py      : 公共符号（BackendProcessError / derive_session_id 等）
  factory.py   : BackendRuntime 协议 + make_backend 工厂函数
  container.py : OhBackendContainer —— 一次性 Docker 容器模式

process 子进程运行时已移除：生产链路为 warm_pool（默认，admission 直接
构造 WarmPoolBackend，不经工厂），工厂仅服务一次性容器模式。
两种后端运行时共享相同的文件系统路径（/workspaces/{sid}/），
因此 COLD 会话可在不同运行时模式间恢复（D3）。
"""

from app.runtime.base import (
    BackendProcessError,
    BACKEND_START_FAILED_CODE,
    derive_session_id,
)
from app.runtime.factory import BackendRuntime, make_backend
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
