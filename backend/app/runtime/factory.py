"""后端运行时抽象 + 工厂函数（WS-C, spec D3）。

BackendRuntime 规范了 supervisor/adapter 对运行时的类型化接口。
make_backend 工厂函数根据 SESSION_RUNTIME 配置选择实现：

  - ``process``（默认）: 现有 oh --backend-only 子进程
  - ``container``: 一次性 Docker 容器（spec D4），通过 attach stream 桥接
  - ``warm_pool``: 预暖容器池中的容器（通过 WS 桥接器连接）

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
    env_overrides: dict[str, str] | None = None,
    skill_names: list[str] | None = None,
) -> BackendRuntime:
    """根据 SESSION_RUNTIME 构建会话后端运行时。

    env_overrides 仅用于 process 运行时。
    容器运行时通过 login_name 获取 env + 挂载。
    预暖池模式不经过此工厂（pool.admission 直接构造 WarmPoolBackend）。
    skill_names：注入 oh-wrapper.sh --skill 的技能目录名（按需复制）。
    """
    if settings.session_runtime == "container":
        from app.runtime.container import OhBackendContainer

        return OhBackendContainer(
            sid=sid, login_name=login_name, cwd=cwd,
            permission_mode=permission_mode,
            session_id=session_id,
            extra_args=extra_args,
            skill_names=skill_names,
        )

    from app.runtime.process import OhBackendProcess

    return OhBackendProcess(
        cwd=cwd,
        permission_mode=permission_mode,
        session_id=session_id,
        extra_args=extra_args,
        env_overrides=env_overrides,
        skill_names=skill_names,
    )
