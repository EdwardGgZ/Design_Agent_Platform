"""后端运行时抽象层：协议 + 工厂 + 公共符号。

- BackendRuntime：supervisor/adapter 对运行时的类型化接口
- make_backend：按 SESSION_RUNTIME 构建运行时（一次性容器模式）；
  warm_pool 由 pool.admission 直接构造 WarmPoolBackend，不经工厂
- BackendProcessError / BACKEND_START_FAILED_CODE：后端启动失败与
  stdin 写入失败的统一错误协议（routers/ws.py 错误帧依赖 exit code 正则）
- derive_session_id：平台侧快照 id 推导（spec D8），warm_pool 容器内
  OH_SESSION_ID / MinIO 存档 key / 快照目录命名与其同源

所有运行时共享同一工作空间路径（/workspaces/{sid}/），
COLD 会话可在不同运行时模式间恢复。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from app.config import settings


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


def make_backend(
    *,
    sid: str,
    login_name: str,
    cwd: Path,
    permission_mode: str,
    session_id: str | None = None,
    extra_args: list[str] | None = None,
    skill_names: list[str] | None = None,
) -> BackendRuntime:
    """根据 SESSION_RUNTIME 构建会话后端运行时（一次性容器模式）。

    skill_names：backend 侧 put_archive 在 start() 前注入技能目录。
    预暖池模式不经过此工厂（pool.admission 直接构造 WarmPoolBackend）；
    未知运行时配置启动即失败（fail-fast），而非静默回退。
    """
    if settings.session_runtime != "container":
        raise RuntimeError(
            f"make_backend 仅支持 SESSION_RUNTIME=container（当前为 "
            f"{settings.session_runtime!r}；warm_pool 由 pool.admission 直接构造）"
        )

    from app.runtime.container import OhBackendContainer

    return OhBackendContainer(
        sid=sid, login_name=login_name, cwd=cwd,
        permission_mode=permission_mode,
        session_id=session_id,
        extra_args=extra_args,
        skill_names=skill_names,
    )
