"""oh --backend-only 子进程封装。

每个会话启动一个 oh 子进程，在独立的 OS 会话/进程组中运行
（``start_new_session=True``），崩溃/超时不影响网关。
提供异步行缓冲 stdout 读取和裸 JSON stdin 写入。
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
from pathlib import Path

from app.config import settings

log = logging.getLogger(__name__)


class BackendProcessError(RuntimeError):
    """子进程无法启动或已退出时抛出。"""


BACKEND_START_FAILED_CODE = "BACKEND_START_FAILED"


class OhBackendProcess:
    """管理一个 ``oh --backend-only`` 子进程。

    stdout 行异步读取到 stdout_lines 队列（asyncio.Queue），
    上层 ProtocolAdapter 从中消费。
    """

    def __init__(
        self,
        *,
        cwd: Path,
        permission_mode: str,
        session_id: str | None = None,
        extra_args: list[str] | None = None,
        openharness_bin: str | None = None,
        env_overrides: dict[str, str] | None = None,
        skill_names: list[str] | None = None,
    ) -> None:
        self._cwd = cwd
        self._permission_mode = permission_mode
        self._session_id = session_id
        self._extra_args = extra_args or []
        self._openharness_bin = openharness_bin or settings.openharness_bin
        self._env_overrides = env_overrides or {}
        # 技能按需注入清单：经 oh-wrapper.sh --skill 按需复制（read-document
        # 恒在首位，由 registry.resolve_skill_names 解析）
        self._skill_names = list(skill_names or [])
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self.stdout_lines: asyncio.Queue[str | None] = asyncio.Queue()
        self._shutting_down = False
        self._exited = False

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc else None

    @property
    def shutting_down(self) -> bool:
        return self._shutting_down

    @property
    def exited(self) -> bool:
        return self._exited

    def build_command(self) -> list[str]:
        """构建 oh 调用命令（服务端固定参数，非用户控制）。"""
        cmd = [
            self._openharness_bin, "--backend-only",
            "--cwd", str(self._cwd),
            "--permission-mode", self._permission_mode,
        ]
        if settings.agent_api_key is not None:
            cmd.extend(["--api-key", settings.agent_api_key.get_secret_value()])
        if self._session_id:
            # 恢复 ID 用平台 derive 会话 id：OpenHarness 已支持 OH_SESSION_ID
            # 注入（runtime.py），快照以该稳定 id 保存，load_session_by_id
            # 可精确命中 session-{id}.json，实现会话/快照一对一绑定。
            # 升级前的旧快照（随机 uuid id）由 cli.py 回退 latest.json。
            cmd.extend(["--resume", self._session_id])
        # 技能按需注入：--skill 是 oh-wrapper.sh 私有参数（按需复制技能目录），
        # 透传前会被其剔除，不会到达真二进制。
        for name in self._skill_names:
            cmd.extend(["--skill", name])
        cmd.extend(self._extra_args)
        return cmd

    async def start(self) -> None:
        """在新会话/进程组中启动子进程。"""
        cmd = self.build_command()
        log.info("启动 oh 后端: cwd=%s resume=%s", self._cwd, self._session_id)
        self._proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(self._cwd),
            env=self._build_env(),
            start_new_session=True,
        )
        self._reader_task = asyncio.create_task(self._read_stdout())

    def _build_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.setdefault("PYTHONUNBUFFERED", "1")
        env.update(self._env_overrides)
        return env

    async def _read_stdout(self) -> None:
        """逐行读取 stdout 入队。EOF 时推送 None 哨兵。"""
        assert self._proc is not None and self._proc.stdout is not None
        try:
            while True:
                raw = await self._proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                await self.stdout_lines.put(line)
        except Exception as exc:
            log.warning("stdout 读取错误: %s", exc)
        finally:
            self._exited = True
            await self.stdout_lines.put(None)

    async def write_line(self, payload: str) -> None:
        """写入一行裸 JSON 到 stdin（无前缀）。"""
        if self._proc is None or self._proc.stdin is None:
            raise BackendProcessError("子进程 stdin 不可用")
        data = (payload + "\n").encode("utf-8")
        self._proc.stdin.write(data)
        try:
            await self._proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            log.warning("stdin 写入失败（进程已退出）")

    async def wait(self, timeout: float | None = None) -> int:
        """等待进程退出，返回退出码。"""
        if self._proc is None:
            return -1
        try:
            if timeout is not None:
                await asyncio.wait_for(self._proc.wait(), timeout=timeout)
            else:
                await self._proc.wait()
        except asyncio.TimeoutError:
            pass
        return self._proc.returncode if self._proc.returncode is not None else -1

    async def shutdown(self, grace: float = 10.0) -> int:
        """优雅关闭（适配器已发送 shutdown 请求，仅等待退出）。"""
        self._shutting_down = True
        return await self.wait(grace)

    async def kill_group(self) -> None:
        """杀死整个进程组（SIGTERM → 5s → SIGKILL）。

        start_new_session=True 使子进程成为会话首领，
        os.killpg 覆盖所有后代进程（Chrome、ffmpeg 等）。
        """
        if self._proc is None:
            return
        self._shutting_down = True
        pid = self._proc.pid
        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            await asyncio.wait_for(self._proc.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            try:
                pgid = os.getpgid(pid)
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            # SIGKILL 后仍设上限等待：D 状态等不可杀进程不能挂死
            # 整个 kill_group 调用链（会阻塞驱逐/关闭流程）。
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=10.0)
            except asyncio.TimeoutError:
                log.warning(
                    "进程 %s 在 SIGKILL 后 10s 仍未退出（可能处于 D 状态），放弃等待",
                    pid,
                )
        if self._reader_task is not None:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except (asyncio.CancelledError, Exception):
                pass


def derive_session_id(cwd: Path) -> str:
    """从 cwd 推导原生快照 ID（spec D8）。

    格式: ``{cwd.name}-{sha1(str(resolve(cwd)))[:12]}``
    在子进程启动前计算，确保 --resume 可用。
    """
    import hashlib

    resolved = str(cwd.resolve())
    digest = hashlib.sha1(resolved.encode("utf-8")).hexdigest()[:12]
    return f"{cwd.name}-{digest}"
