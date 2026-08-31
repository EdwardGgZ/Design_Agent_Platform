"""后端运行时抽象 + 工厂函数（WS-C, spec D3）。

BackendRuntime 规范了 supervisor/adapter 对运行时的类型化接口。
make_backend 工厂函数根据 SESSION_RUNTIME 配置选择实现：

  - ``container``: 一次性 Docker 容器，通过 attach stream 桥接
  - ``warm_pool``: 预暖容器池中的容器（通过 WS 桥接器连接）

process 子进程运行时已移除：warm_pool 由 pool.admission 直接构造
WarmPoolBackend（不经工厂），工厂仅服务一次性容器模式。

所有运行时共享同一工作空间路径（/workspaces/{sid}/），
COLD 会话可在不同运行时模式间恢复。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from app.config import settings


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
