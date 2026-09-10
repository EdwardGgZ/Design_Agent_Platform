"""后端运行时抽象层：协议 + 公共符号。

- BackendRuntime：supervisor/adapter 对运行时的类型化接口
  （唯一实现为 pool.bridge.WarmPoolBackend，由 pool.admission 构造）
- BackendProcessError / BACKEND_START_FAILED_CODE：后端启动失败与
  stdin 写入失败的统一错误协议（routers/ws.py 错误帧依赖 exit code 正则）
- derive_session_id：平台侧快照 id 推导（spec D8），warm_pool 容器内
  OH_SESSION_ID / MinIO 存档 key / 快照目录命名与其同源
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


class BackendProcessError(RuntimeError):
    """后端运行时无法启动、已退出或 stdin 不可用时抛出。"""


BACKEND_START_FAILED_CODE = "BACKEND_START_FAILED"


def derive_session_id(cwd: Path) -> str:
    """从 cwd 推导原生快照 ID（spec D8）。

    格式: ``{cwd.name}-{sha1(str(resolve(cwd)))[:12]}``
    在子进程启动前计算，确保 --resume 可用。
    """
    resolved = str(cwd.resolve())
    digest = hashlib.sha1(resolved.encode("utf-8")).hexdigest()[:12]
    return f"{cwd.name}-{digest}"


@runtime_checkable
class BackendRuntime(Protocol):
    """supervisor/ProtocolAdapter 对后端运行时的抽象接口。"""

    stdout_lines: Any  # asyncio.Queue[str | None]——None 为 EOF/崩溃哨兵

    @property
    def pid(self) -> int | None: ...

    @property
    def shutting_down(self) -> bool: ...

    @property
    def exited(self) -> bool: ...

    async def start(self) -> None: ...

    async def write_line(self, payload: str) -> None: ...

    async def wait(self, timeout: float | None = None) -> int: ...

    async def shutdown(self, grace: float = 10.0) -> int: ...

    async def kill_group(self) -> None: ...
