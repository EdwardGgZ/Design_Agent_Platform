"""后端运行时层 —— oh 会话的运行模式抽象。

子模块:
  factory.py : BackendRuntime 协议 + 公共符号（错误协议 / 快照 id 推导）

运行时唯一实现为 pool.bridge.WarmPoolBackend（预暖池容器桥接，由
pool.admission 构造），共享文件系统路径 /workspaces/{sid}/。
"""

from app.runtime.factory import (
    BackendRuntime,
    BackendProcessError,
    BACKEND_START_FAILED_CODE,
    derive_session_id,
)

__all__ = [
    "BackendRuntime",
    "BackendProcessError",
    "BACKEND_START_FAILED_CODE",
    "derive_session_id",
]
