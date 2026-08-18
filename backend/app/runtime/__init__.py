"""后端运行时层 —— oh 会话的多种运行模式抽象。

子模块:
  factory.py   : BackendRuntime 协议 + make_backend 工厂函数
  process.py   : OhBackendProcess —— oh --backend-only 子进程（默认模式）
  container.py : OhBackendContainer —— 一次性 Docker 容器模式

两种后端运行时共享相同的文件系统路径（/workspaces/{sid}/），
因此 COLD 会话可在不同运行时模式间恢复（D3）。
"""

from app.runtime.factory import BackendRuntime, make_backend
from app.runtime.process import (
    OhBackendProcess,
    BackendProcessError,
    BACKEND_START_FAILED_CODE,
    derive_session_id,
)
from app.runtime.container import OhBackendContainer, reclaim_orphan_containers

__all__ = [
    "BackendRuntime",
    "make_backend",
    "OhBackendProcess",
    "BackendProcessError",
    "BACKEND_START_FAILED_CODE",
    "derive_session_id",
    "OhBackendContainer",
    "reclaim_orphan_containers",
]
