"""一次性 Docker 容器后端（spec D4）。

一会话一容器，通过 docker attach stream 桥接：
  - 创建：stdin_open + 租户暂存 + 共享卷挂载 + 资源限制 + 安全基线
  - 附加/读取：aiodocker 解复用 stream 帧 → 合并到 stdout_lines 队列
  - 销毁：强制删除，永不重用（无跨租户残留）

kill_group = SIGTERM → 5s → delete(force=True)：容器本身即进程组。
"""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

from app.config import settings
from app.runtime.base import BackendProcessError
from app.pool.skills import put_skills

log = logging.getLogger(__name__)

# 从网关传递给会话容器的环境变量前缀（provider keys + Chrome/hyperframes 配置）
_ENV_PASSTHROUGH_PREFIXES = (
    "ANTHROPIC_", "OPENAI_", "QWENTTS_", "QWENASR_",
    "HYPERFRAMES_", "PRODUCER_", "CHROME_",
    "OPENHARNESS_PERMISSION_MODE",
)


def _mem_to_bytes(spec: str) -> int:
    """解析内存规格（2g / 512m / 1024）→ 字节。"""
    m = re.fullmatch(r"(\d+)([kmg]?)", spec.strip().lower())
    if not m:
        raise ValueError(f"无效内存限制: {spec!r}")
    mult = {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}[m.group(2)]
    return int(m.group(1)) * mult


def _parse_binds(raw: str) -> list[str]:
    return [b.strip() for b in raw.split(",") if b.strip()]


class OhBackendContainer:
    """管理一个一次性 oh --backend-only 容器（BackendRuntime 协议）。"""

    def __init__(
        self,
        *,
        sid: str,
        login_name: str,
        cwd: Path,
        permission_mode: str,
        session_id: str | None = None,
        extra_args: list[str] | None = None,
        skill_names: list[str] | None = None,
        docker_factory=None,  # 测试接缝
    ) -> None:
        self._sid = sid
        self._login_name = login_name
        self._cwd = cwd
        self._permission_mode = permission_mode
        self._session_id = session_id
        self._extra_args = extra_args or []
        # 技能注入清单：由 backend 在容器 start() 之前 put_archive 注入
        # （read-document 恒在首位，由 registry.resolve_skill_names 解析）。
        # 会话容器不挂 /skills 全量源，容器内严格只有本会话所需技能。
        self._skill_names = list(skill_names or [])
        self._docker_factory = docker_factory

        self._docker = None
        self._container = None
        self._stream = None
        self._reader_task: asyncio.Task[None] | None = None
        self._waiter_task: asyncio.Task[None] | None = None
        self.stdout_lines: asyncio.Queue[str | None] = asyncio.Queue()
        self._shutting_down = False
        self._exited = False
        self._eof_sent = False
        self._exit_code: int | None = None

    @property
    def pid(self) -> int | None:
        return None  # 无宿主机可见 pid

    @property
    def shutting_down(self) -> bool:
        return self._shutting_down

    @property
    def exited(self) -> bool:
        return self._exited

    def build_command(self) -> list[str]:
        """同进程模式的 oh 调用命令（容器内真二进制，绕过 wrapper）。"""
        cmd = [
            settings.session_container_oh_bin, "--backend-only",
            "--cwd", str(self._cwd),
            "--permission-mode", self._permission_mode,
        ]
        if settings.agent_api_key is not None:
            cmd.extend(["--api-key", settings.agent_api_key.get_secret_value()])
        if self._session_id:
            cmd.extend(["--resume", self._session_id])
        # 技能不经命令行：由 backend 在 start() 之前 put_archive 注入容器
        # 技能目录（见 start），oh 启动扫描时即已就绪。
        cmd.extend(self._extra_args)
        return cmd

    def build_container_config(self) -> dict:
        """构建 Docker create 负载。"""
        import os

        # TZ=Asia/Shanghai：容器时区固定为北京（Env 整体替换镜像 ENV，须显式注入；
        # /etc/localtime 已随镜像烘焙，无需挂载）
        env = ["PYTHONUNBUFFERED=1", "TZ=Asia/Shanghai"]
        for key, value in os.environ.items():
            if key.startswith(_ENV_PASSTHROUGH_PREFIXES):
                env.append(f"{key}={value}")
        env.append(f"OPENHARNESS_CONFIG_DIR={settings.local_data_root / self._login_name / 'config'}")
        env.append(f"OPENHARNESS_DATA_DIR={settings.local_data_root / self._login_name / 'data'}")
        # 固定会话 id 注入：OpenHarness runtime.py 优先读 OH_SESSION_ID，
        # 使快照以平台 derive id 保存，--resume 可精确命中（一对一绑定）。
        if self._session_id:
            env.append(f"OH_SESSION_ID={self._session_id}")

        host_config: dict = {
            "Binds": _parse_binds(settings.container_binds),
            "Memory": _mem_to_bytes(settings.container_mem_limit),
            "NanoCpus": int(settings.container_cpus * 1_000_000_000),
            "PidsLimit": settings.container_pids_limit,
            "SecurityOpt": ["no-new-privileges:true"],
            "ShmSize": 1024 ** 3,  # Chrome headless-shell 需要 /dev/shm
        }
        if settings.container_cap_drop:
            host_config["CapDrop"] = ["ALL"]

        return {
            "Image": settings.session_image,
            "Cmd": self.build_command(),
            "WorkingDir": str(self._cwd),
            "Env": env,
            "OpenStdin": True, "StdinOnce": False,
            "AttachStdin": True, "AttachStdout": True, "AttachStderr": True,
            "Tty": False, "Entrypoint": [],
            "Labels": {
                "oh.sid": self._sid,
                "oh.login_name": self._login_name,
            },
            "HostConfig": host_config,
        }

    def _make_docker(self):
        if self._docker_factory is not None:
            return self._docker_factory()
        import aiodocker
        return aiodocker.Docker(url=settings.docker_host or None)

    async def start(self) -> None:
        """create → attach → start（先 attach 确保不丢失早期输出）。"""
        import uuid as _uuid

        self._docker = self._make_docker()
        name = f"oh-session-{self._sid[:13]}-{_uuid.uuid4().hex[:6]}"
        log.info("启动 oh 后端容器: sid=%s name=%s", self._sid, name)
        self._container = await self._docker.containers.create(
            config=self.build_container_config(), name=name,
        )
        # 技能分发：容器 start() 之前注入（真二进制启动即扫描技能目录，
        # 激活后注入会竞态导致首轮无技能）。此时无法 exec 清理（容器未
        # 运行），但镜像已烘焙技能空目录，天然无残留。
        if self._skill_names:
            try:
                await put_skills(self._docker, name, self._skill_names, clean=False)
            except Exception as exc:
                log.warning("技能分发失败 (sid=%s): %s", self._sid, exc)
        self._stream = self._container.attach(
            stdin=True, stdout=True, stderr=True, logs=True,
        )
        await self._stream.__aenter__()
        await self._container.start()
        self._reader_task = asyncio.create_task(self._read_stream())
        self._waiter_task = asyncio.create_task(self._watch_exit())

    async def _read_stream(self) -> None:
        """解复用 attach 帧 → 合并行缓冲 → 入队。"""
        buf = b""
        try:
            while True:
                msg = await self._stream.read_out()
                if msg is None:
                    break
                buf += msg.data
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    line = raw.decode("utf-8", errors="replace").rstrip("\r")
                    await self.stdout_lines.put(line)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("容器 attach 读取错误 (sid=%s): %s", self._sid, exc)
        finally:
            if buf:
                await self.stdout_lines.put(buf.decode("utf-8", errors="replace").rstrip("\r"))
            await self._put_eof()

    async def _watch_exit(self) -> None:
        """第二 EOF 保险（D4）：容器退出 → 哨兵，即使 attach 流卡死。"""
        try:
            result = await self._container.wait()
            self._exit_code = (result or {}).get("StatusCode")
        except asyncio.CancelledError:
            raise
        except Exception:
            return
        await self._put_eof()

    async def _put_eof(self) -> None:
        """幂等 EOF 哨兵：_read_stream 与 _watch_exit 双通道只入队一个
        None，避免消费方收到重复 EOF（此前可能连续入队两个哨兵）。"""
        if self._eof_sent:
            return
        self._eof_sent = True
        self._exited = True
        await self.stdout_lines.put(None)

    async def write_line(self, payload: str) -> None:
        """写入一行裸 JSON 到容器 stdin；失败上抛 BackendProcessError。

        与进程后端（app/runtime/base.py 错误协议）语义一致：静默吞掉写入异常会让
        上层误以为提交成功，turn 永远等不到响应；上层已有对该异常的
        统一处理（错误帧 / COLD 收敛）。
        """
        if self._stream is None:
            raise BackendProcessError("容器 stdin 不可用")
        try:
            await self._stream.write_in((payload + "\n").encode("utf-8"))
        except Exception as exc:
            log.warning("容器 stdin 写入失败 (sid=%s): %s", self._sid, exc)
            raise BackendProcessError(f"容器 stdin 写入失败: {exc}") from exc

    async def wait(self, timeout: float | None = None) -> int:
        if self._container is None:
            return -1
        try:
            if timeout is not None:
                result = await asyncio.wait_for(self._container.wait(), timeout=timeout)
            else:
                result = await self._container.wait()
            self._exit_code = (result or {}).get("StatusCode", -1)
        except asyncio.TimeoutError:
            pass
        except Exception:
            pass
        return self._exit_code if self._exit_code is not None else -1

    async def shutdown(self, grace: float = 10.0) -> int:
        """优雅退出：等待容器停止后销毁。"""
        self._shutting_down = True
        code = await self.wait(grace)
        await self._dispose()
        return code

    async def kill_group(self) -> None:
        """SIGTERM → 5s → force delete（覆盖所有后代进程）。"""
        if self._container is None:
            return
        self._shutting_down = True
        try:
            await self._container.kill(signal="SIGTERM")
        except Exception:
            pass
        try:
            await asyncio.wait_for(self._container.wait(), timeout=5.0)
        except Exception:
            pass
        await self._dispose()

    async def _dispose(self) -> None:
        """销毁容器：永远不会重用（无跨租户污染风险）。"""
        for task_attr in ("_reader_task", "_waiter_task"):
            task = getattr(self, task_attr)
            if task is not None:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
                setattr(self, task_attr, None)
        if self._stream is not None:
            try:
                await self._stream.__aexit__(None, None, None)
            except Exception:
                pass
            self._stream = None
        if self._container is not None:
            try:
                await self._container.delete(force=True)
            except Exception:
                pass
            self._container = None
        if self._docker is not None:
            try:
                await self._docker.close()
            except Exception:
                pass
            self._docker = None
        await self._put_eof()


async def reclaim_orphan_containers(
    active_sids: set[str],
) -> int:
    """清理无活跃会话的孤立容器（D6）。

    通过 oh.sid 标签过滤，仅匹配本平台创建的会话容器，
    不会误伤 postgres/minio/backend 等其他容器。
    返回回收数量。
    """
    import aiodocker

    docker = aiodocker.Docker(url=settings.docker_host or None)
    reclaimed = 0
    try:
        containers = await docker.containers.list(
            all=True, filters={"label": ["oh.sid"]},
        )
        victims: list[tuple[object, str]] = []
        for container in containers:
            info = await container.show()
            labels = (info.get("Config") or {}).get("Labels") or {}
            sid = labels.get("oh.sid", "")
            if sid in active_sids:
                continue
            victims.append((container, sid))
        for container, sid in victims:
            try:
                await container.delete(force=True)
                reclaimed += 1
                log.info("已回收孤立容器 (sid=%s)", sid)
            except Exception as exc:
                log.warning("孤立容器删除失败 (sid=%s): %s", sid, exc)
    finally:
        await docker.close()
    if reclaimed:
        log.info("孤立容器扫描：回收 %d 个容器", reclaimed)
    return reclaimed
