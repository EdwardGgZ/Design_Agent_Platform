"""容器预暖池管理器 —— 一会话一容器的底层基础设施。

架构

  每个预暖容器（oh-pool-{0..N-1}）内运行一个 pool_agent 管理进程。
  WarmPool 通过 HTTP（控制端口）管理容器生命，WarmPoolBackend 通过
  WebSocket 将 oh 子进程的 stdin/stdout 桥接到 supervisor。

容器生命周期

  IDLE → [acquire] → ASSIGNING → ACTIVE → [release] → RESETTING → IDLE

会话流程

  激活：
    1. acquire() 选空闲容器
    2. POST /activate → 容器内 pool_agent
    3. pool_agent 从 MinIO 恢复存档 → 启动 oh
    4. WarmPoolBackend 桥接 WS → oh stdin/stdout

  停用：
    1. release() → pool_agent deactivate
    2. pool_agent 保存存档到 MinIO → 终止 oh → 清理工作空间
    3. 容器恢复 IDLE → 等待下一个会话
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional

import aiohttp
import aiodocker  # type: ignore[import-untyped]

from app.config import settings
from app.pool.skills import clear_skills, put_skills

logger = logging.getLogger(__name__)


def _parse_mem_limit(value: str | None) -> int:
    """解析容器内存上限为字节数（支持 g/m/k 后缀与小数）。

    非法/空值回退 0（不限制）并告警，避免 int() 转换崩溃。
    """
    if not value:
        return 0
    try:
        v = value.strip().lower()
        if v.endswith("g"):
            return int(float(v[:-1]) * 1024 ** 3)
        if v.endswith("m"):
            return int(float(v[:-1]) * 1024 ** 2)
        if v.endswith("k"):
            return int(float(v[:-1]) * 1024)
        return int(float(v))
    except ValueError:
        logger.warning("无法解析 container_mem_limit=%r，回退为不限制", value)
        return 0


class PoolSlotState(str, Enum):
    """槽位状态枚举。"""
    IDLE = "idle"
    ASSIGNING = "assigning"
    ACTIVE = "active"
    RESETTING = "resetting"
    DEGRADED = "degraded"


@dataclass
class PoolSlot:
    """预暖池中的一个槽位（对应一个 Docker 容器）。"""
    index: int
    container_name: str
    control_port: int
    state: PoolSlotState = PoolSlotState.IDLE
    session_id: Optional[str] = None
    # 当前会话的用户标识：值即 backend 的 login_name（字段名沿用池控制面协议
    # 的 tenant_id，与 /activate 请求体同名；tenant 维度本身已移除）
    tenant_id: Optional[str] = None
    session_type: Optional[str] = None
    container_id: Optional[str] = None
    ws_port: int = 0

    @property
    def control_url(self) -> str:
        return f"http://{self.container_name}:{self.control_port}"

    @property
    def ws_url(self) -> str:
        # 池侧 WS 应用将 WebSocket 端点挂在 /ws 路径下；
        # 不带路径的 ws://host:port 会被 Starlette 以 403 拒绝
        # （WSServerHandshakeError -> 创建会话 500）。
        return f"ws://{self.container_name}:{self.ws_port}/ws"


class WarmPool:
    """预暖容器池管理器。

    用法::

        pool = WarmPool()
        await pool.initialize()          # 启动时创建 N 个容器

        slot = await pool.acquire(...)   # 激活会话
        ws_url = slot.ws_url             # 将客户端 WS 路由到此地址

        await pool.release(slot.index)   # 停用会话，归还容器
    """

    def __init__(self) -> None:
        self._size: int = settings.warm_pool_size
        self._prefix: str = settings.warm_pool_container_prefix
        self._network: str = settings.warm_pool_network
        self._control_port_base: int = settings.warm_pool_control_port_base
        self._ws_port_base: int = settings.warm_pool_ws_port_base
        self._image: str = settings.session_image
        self._skills_root: str = settings.skills_root
        self._slots: list[PoolSlot] = []
        self._lock = asyncio.Lock()
        self._session: Optional[aiohttp.ClientSession] = None
        self._docker: Optional[aiodocker.Docker] = None
        self._initialized = False
        # 宿主源码目录（供池容器 bind 挂载）。.env 显式配置优先；
        # 留空则由 _discover_host_dirs 启动时从自身容器挂载自动反查。
        # 注意：技能不再挂载进池容器（/skills 全量源），改由 backend 侧
        # 按 session_type 打包注入（见 distribute_skills）。
        self._host_backend_dir: str = settings.host_backend_dir

    # ── 初始化 / 关闭 ───────────────────────────────────────────────────

    async def initialize(self) -> None:
        """预创建全部 N 个容器。"""
        async with self._lock:
            if self._initialized:
                return

            self._session = aiohttp.ClientSession()
            # DOCKER_HOST 可指向白名单代理（compose 默认 tcp://docker-socket-proxy:2375）
            self._docker = aiodocker.Docker(url=settings.docker_host or None)

            logger.info("初始化预暖池：%d 个容器（前缀=%s）", self._size, self._prefix)

            # 重启容错：清理同名旧容器，避免 409 Conflict（容器名被占用）
            await self._cleanup_stale_containers()

            # 宿主目录自动发现：.env 未配置绝对路径时，从自身容器的
            # bind 挂载反查 Compose 解析后的宿主绝对路径（见 _discover_host_dirs）
            await self._discover_host_dirs()

            for i in range(self._size):
                slot = PoolSlot(
                    index=i,
                    container_name=f"{self._prefix}-{i}",
                    control_port=self._control_port_base + i,
                    ws_port=self._ws_port_base + i,
                )
                self._slots.append(slot)

            tasks = [self._create_container(slot) for slot in self._slots]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for i, result in enumerate(results):
                if isinstance(result, Exception):
                    logger.error("槽位 %d 初始化失败：%s", i, result)
                    self._slots[i].state = PoolSlotState.DEGRADED

            idle_count = sum(1 for s in self._slots if s.state == PoolSlotState.IDLE)
            degraded_count = sum(1 for s in self._slots if s.state == PoolSlotState.DEGRADED)
            logger.info("预暖池就绪：%d IDLE, %d DEGRADED", idle_count, degraded_count)
            self._initialized = True

    async def _cleanup_stale_containers(self) -> None:
        """删除之前遗留的同名容器（运行或已退出），避免创建时报 409 冲突。

        按 oh.pool=warm 标签过滤（本平台创建的池容器独有标识），再叠加
        名称前缀校验 —— 避免同宿主机上其他项目恰好有同名前缀容器时误删。
        """
        try:
            existing = await self._docker.containers.list(
                all=True, filters={"label": ["oh.pool=warm"]},
            )
        except Exception as exc:
            logger.warning("清理旧容器时列举失败，跳过：%s", exc)
            return
        prefix = f"{self._prefix}-"
        for c in existing:
            name = c._container.get("Names", [""])[0].lstrip("/")
            if not name.startswith(prefix):
                continue
            try:
                await c.delete(force=True)
                logger.info("已清理残留预热容器：%s", name)
            except Exception as exc:
                logger.warning("清理容器 %s 失败：%s", name, exc)
        # 等待 daemon 释放容器名，避免后续 create 立即 409 竞态
        await asyncio.sleep(1.0)

    async def _discover_host_dirs(self) -> None:
        """自动发现宿主机源码 / 技能 / 工作区根目录，替代 .env 里的绝对路径。

        为什么需要宿主绝对路径：Docker Engine API 创建容器时要求宿主侧路径
        必须为绝对路径（相对路径会相对 daemon 工作目录解析，不可用）。而
        docker-compose.yml 已把 ``./backend -> /opt/design-agent-backend``、
        ``./skills -> /skills`` 挂进本容器（Compose 会把相对路径解析为宿主
        绝对路径），因此 inspect 自身容器的 bind 挂载即可拿到与 compose 一致
        的宿主绝对路径 —— 无需在 .env 写死。

        仅当 .env 未显式配置 HOST_BACKEND_DIR 时生效（显式配置优先）；
        backend 进程不在容器内（本地直连 daemon）时自动跳过。技能源不再挂载进池容器。
        """
        if self._docker is None:
            return
        if self._host_backend_dir:
            return
        try:
            info = await self._inspect_own_container()
            for mnt in (info or {}).get("Mounts") or []:
                src = mnt.get("Source") or ""
                dst = (mnt.get("Destination") or "").rstrip("/")
                if dst == "/opt/design-agent-backend" and not self._host_backend_dir:
                    self._host_backend_dir = src
            logger.info(
                "宿主目录自动发现：backend=%r",
                self._host_backend_dir or "（未挂载）",
            )
        except Exception as exc:
            logger.warning(
                "宿主目录自动发现失败（保留 .env 显式配置/留空不挂载）：%s", exc
            )

    async def _inspect_own_container(self) -> Optional[dict[str, Any]]:
        """定位并 inspect 后端自身所在容器（优先 hostname，回退全量扫描）。"""
        try:
            me = socket.gethostname()
            if me:
                container = await self._docker.containers.get(me)  # type: ignore[union-attr]
                # aiodocker 0.27+：DockerContainer 的 inspect 为 show()
                info = await container.show()
                if info:
                    return info
        except Exception:
            pass
        # hostname 不可用（如本地直连 daemon）：扫描同时挂载了 backend 源码
        # 与 skills 的容器。此刻旧池容器已被 _cleanup_stale_containers 清理，
        # 命中者即为后端自身容器。
        try:
            containers = await self._docker.containers.list()  # type: ignore[union-attr]
        except Exception:
            return None
        for c in containers:
            try:
                c_info = await c.show()
            except Exception:
                continue
            mnts = {
                (m.get("Destination") or "").rstrip("/")
                for m in (c_info or {}).get("Mounts") or []
            }
            if "/opt/design-agent-backend" in mnts and "/skills" in mnts:
                return c_info
        return None

    async def shutdown(self) -> None:
        """优雅关闭：停用活跃会话 → 移除全部容器。

        ACTIVE 槽先尽力 deactivate（存档到 MinIO + 停 oh），随后与
        其余槽位一并移除容器 —— 与本方法文档语义一致（此前 ACTIVE 槽
        只 reset 不 remove，会在宿主机残留池容器）。
        """
        logger.info("正在关闭预暖池...")
        for slot in self._slots:
            if slot.state == PoolSlotState.ACTIVE:
                await self._force_reset_slot(slot)
        tasks = [self._remove_container(slot) for slot in self._slots]
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._session:
            await self._session.close()
        if self._docker:
            await self._docker.close()
        logger.info("预暖池已关闭")

    # ── 容器生命周期 ────────────────────────────────────────────────────

    async def _create_container(self, slot: PoolSlot) -> None:
        """创建并启动单个池容器。"""
        logger.info("创建容器 %s（控制端口=%d, WS端口=%d）",
                     slot.container_name, slot.control_port, slot.ws_port)

        env_list = [
            # 容器时区固定为北京（Docker API 的 Env 整体替换镜像 ENV，须显式注入；
            # /etc/localtime 已随镜像烘焙，无需挂载）
            "TZ=Asia/Shanghai",
            f"CONTROL_PORT={slot.control_port}",
            f"WS_PORT={slot.ws_port}",
            f"MINIO_ENDPOINT={settings.minio_endpoint or 'minio:9000'}",
            f"MINIO_ACCESS_KEY={settings.minio_access_key.get_secret_value() if settings.minio_access_key else 'minioadmin'}",
            f"MINIO_SECRET_KEY={settings.minio_secret_key.get_secret_value() if settings.minio_secret_key else 'minioadmin'}",
            f"SESSION_MINIO_BUCKET={settings.session_minio_bucket}",
            f"SESSION_MINIO_PREFIX={settings.session_minio_prefix}",
            f"MINIO_SECURE={'true' if settings.minio_secure else 'false'}",
            # 不注入 OPENHARNESS_BIN：pool_agent 直接运行真二进制
            # /opt/venv/bin/oh（技能由 backend 侧 put_archive 注入）
            f"SKILLS_ROOT={self._skills_root}",
            f"WORKSPACE_ROOT={settings.workspace_root}",
            f"WORKSPACE_SYNC_IGNORE={settings.workspace_sync_ignore}",
        ]
        # 模型网关**不注入容器级 env**：MODELS 注册表经 MODEL_GATEWAYS 下发（见下），
        # 由池容器按目标模型写入 settings.json / credentials.json（唯一事实源）。
        # 原因：OPENHARNESS_BASE_URL 在 oh 的 _apply_env_overrides 里是**无条件**覆盖，
        # 留着会把按模型切换的 base_url 压回默认网关（即"请求打到旧网关/Network
        # error"的来源之一）。同理绝不注入 OPENHARNESS_MODEL——它会无条件覆盖顶层
        # model，把容器内 `/model` 的切换结果压回 env 值。
        # 完整模型列表：pool_agent 启动时写入 settings.json 的 allowed_models，
        # 使容器内裸 `oh` 可多模型切换（见 app/pool/agent.py::_write_oh_settings）
        all_models = ",".join(e.name for e in settings.effective_models)
        if all_models:
            env_list.append(f"MODEL_OPTIONS={all_models}")
        # 全量网关注册表：容器 settings.json 是网关唯一事实源，容器按目标模型
        # 重写 settings.json / 凭据，使跨网关切换不重建进程（见
        # app/pool/agent.py::_write_oh_settings、session/turn.py 切模主路径）。
        payload = settings.model_gateways_payload()
        if payload:
            env_list.append(f"MODEL_GATEWAYS={json.dumps(payload)}")
        # Qwen 语音服务透传：QwenTTS 克隆 TTS / QwenASR 远端转写变量原样透传
        # （含空值——技能侧"非空即启用"判定与未设置语义等价）。真正消费者是
        # 容器内 oh 进程 spawn 的技能脚本（tts.mjs / qwenasr.mjs）。
        for key, value in os.environ.items():
            if key.startswith(("QWENTTS_", "QWENASR_")):
                env_list.append(f"{key}={value}")
        # openharness 行为调优透传：pool_agent 启动时写入 settings.json（见
        # app/pool/agent.py::_write_oh_settings）。窗口/阈值/输出上限是 profile
        # （网关）级单一值，不做 per-model；留空则用 pool_agent 内置默认。
        for key in (
            "OPENHARNESS_TIMEOUT",
            "OPENHARNESS_MAX_TOKENS",
            "OPENHARNESS_CONTEXT_WINDOW_TOKENS",
            "OPENHARNESS_AUTO_COMPACT_THRESHOLD_TOKENS",
            # 禁外网开关（默认关闭网络豁免即禁网）：显式置 false 才放行，
            # 内网生产部署保持默认即可。
            "OPENHARNESS_DENY_NETWORK",
        ):
            if os.environ.get(key):
                env_list.append(f"{key}={os.environ[key]}")

        # vision 模型：平台侧配置 VISION_*，以 oh 原生变量名注入池容器，
        # 最终写进容器 settings.json 的 vision 块。
        vision_env = {
            "OPENHARNESS_VISION_MODEL": settings.vision_model,
            "OPENHARNESS_VISION_BASE_URL": settings.vision_base_url,
            "OPENHARNESS_VISION_API_KEY": (
                settings.vision_api_key.get_secret_value()
                if settings.vision_api_key
                else ""
            ),
        }
        for key, value in vision_env.items():
            if value:
                env_list.append(f"{key}={value}")

        container_config: dict[str, Any] = {
            "Cmd": ["-m", "app.pool.agent"],
            "Entrypoint": ["python"],
            "Image": self._image,
            "Hostname": slot.container_name,
            "Env": env_list,
            "HostConfig": {
                "NetworkMode": self._network,
                "Memory": _parse_mem_limit(settings.container_mem_limit),
                "NanoCpus": int(settings.container_cpus * 1e9) if settings.container_cpus else 0,
                "PidsLimit": settings.container_pids_limit,
                # Chrome headless-shell 渲染视频帧需要充足的 /dev/shm：
                # Docker 默认仅 64MB，池容器此前未设置导致 oh 被动辄
                # SIGKILL（exit=-9，视频任务十余秒即被杀）。
                "ShmSize": 1024 ** 3,
                # 用 daemon 内建 tini（docker-init）作 PID 1：oh 被 SIGKILL 时
                # 其 spawn 的 Chrome/ffmpeg/node 变孤儿并被 PID 1 收养，而
                # python（agent）不 reap 非亲缘子进程 → 僵尸进程堆积，占用
                # PidsLimit 名额，最终 "Resource temporarily unavailable"。
                "Init": True,
                # 挂载宿主当前源码（与 backend 同源）覆盖镜像内可能过期的
                # 代码 —— 只读挂载：容器内 oh 以 full_auto 运行，绝不可
                # 写宿主网关源码（安全加固）。
                "Binds": (
                    [f"{self._host_backend_dir}:/opt/design-agent-backend:ro"]
                    if self._host_backend_dir
                    else []
                ),
            },
            "Labels": {
                "oh.pool": "warm",
                "oh.pool.slot": str(slot.index),
            },
        }

        binds = [b.strip() for b in settings.container_binds.split(",") if b.strip()]
        # 覆盖镜像内可能过期的源码：挂载宿主当前源码（与 backend 同源），
        # 否则池容器运行镜像内的旧代码（如 session.py 的 IndentationError）。
        # 只读：容器内不可写网关源码（安全加固）。
        if self._host_backend_dir:
            source_bind = f"{self._host_backend_dir}:/opt/design-agent-backend:ro"
            if source_bind not in binds:
                binds.append(source_bind)
        # 技能不再挂载进池容器（严格只有当前会话所需技能）：backend 侧按
        # session_type 打包注入容器技能目录（见 distribute_skills / pool.skills）。
        # 注意：池容器**不**挂载工作区共享卷 —— 需求文档与工作区产物均位于
        # 容器私有层，仅对应会话容器可见（隔离）；backend 侧权威副本通过
        # 控制端口同步（见 app.pool.requirement_docs）。
        container_config["HostConfig"]["Binds"] = binds

        container_config.setdefault("ExposedPorts", {})
        container_config["ExposedPorts"][f"{slot.ws_port}/tcp"] = {}
        container_config["HostConfig"].setdefault("PortBindings", {})
        container_config["HostConfig"]["PortBindings"][f"{slot.ws_port}/tcp"] = [
            {"HostPort": str(slot.ws_port)}
        ]

        try:
            c = await self._docker.containers.create(config=container_config, name=slot.container_name)  # type: ignore[union-attr]
            slot.container_id = c.id
            await c.start()
            logger.info("容器 %s 已启动（docker_id=%s）", slot.container_name, c.id[:12])

            await self._wait_for_agent(slot, timeout=90.0)
            slot.state = PoolSlotState.IDLE
            logger.info("容器 %s 就绪（IDLE）", slot.container_name)

        except Exception as exc:
            logger.error("创建容器 %s 失败：%s", slot.container_name, exc)
            slot.state = PoolSlotState.DEGRADED
            try:
                existing = await self._docker.containers.get(slot.container_name)  # type: ignore[union-attr]
                await existing.delete(force=True)
            except Exception:
                pass

    async def _wait_for_agent(self, slot: PoolSlot, timeout: float = 30.0) -> None:
        """轮询 agent 健康检查直到就绪。"""
        deadline = asyncio.get_event_loop().time() + timeout
        while asyncio.get_event_loop().time() < deadline:
            try:
                async with self._session.get(  # type: ignore[union-attr]
                    f"{slot.control_url}/health", timeout=aiohttp.ClientTimeout(total=3),
                ) as resp:
                    if resp.status == 200:
                        return
            except Exception:
                pass
            await asyncio.sleep(0.5)
        raise TimeoutError(f"Agent {slot.container_name} 在 {timeout}s 内未就绪")

    async def _remove_container(self, slot: PoolSlot) -> None:
        """移除 Docker 容器。"""
        try:
            c = await self._docker.containers.get(slot.container_id or slot.container_name)  # type: ignore[union-attr]
            await c.stop(timeout=5)
            await c.delete(force=True)
            logger.info("已移除容器 %s", slot.container_name)
        except Exception as exc:
            logger.warning("移除容器 %s 失败：%s", slot.container_name, exc)

    async def _force_reset_slot(self, slot: PoolSlot) -> None:
        """强制重置槽位（关闭时使用）。"""
        try:
            async with self._session.post(  # type: ignore[union-attr]
                f"{slot.control_url}/reset",
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status == 200:
                    slot.state = PoolSlotState.IDLE
        except Exception:
            pass

    # ── acquire / release（核心 API）────────────────────────────────────

    async def acquire(
        self,
        *,
        session_id: str,
        # 用户标识（值即 backend 的 login_name，由 admission 以
        # tenant_id=login_name 透传；字段名与容器 /activate 协议保持一致）
        tenant_id: str,
        session_type: str,
        extra_args: Optional[list[str]] = None,
        env_vars: Optional[dict[str, str]] = None,
        skill_names: Optional[list[str]] = None,
        timeout: float = 30.0,
    ) -> PoolSlot:
        """获取一个 IDLE 容器用于新会话。

        返回分配的槽位。调用方应将客户端 WS 路由到 slot.ws_url。
        skill_names：在 POST /activate（启动 oh）**之前**注入容器技能目录
        的技能清单——oh 启动时即扫描技能目录，激活后再注入会竞态
        （首轮拿不到技能，清空步骤还可能与 oh 读取并发冲突）。
        """
        deadline = asyncio.get_event_loop().time() + timeout
        last_error: Optional[Exception] = None

        while True:
            # 锁内原子认领：IDLE → ASSIGNING（避免并发重复分配同一槽位）
            async with self._lock:
                idle = None
                for slot in self._slots:
                    if slot.state == PoolSlotState.IDLE:
                        idle = slot
                        break
                if idle is not None:
                    idle.state = PoolSlotState.ASSIGNING

            if idle is None:
                if asyncio.get_event_loop().time() >= deadline:
                    raise RuntimeError(
                        f"无空闲容器可用（池大小={self._size}），所有槽位繁忙"
                    )
                await asyncio.sleep(0.5)
                continue

            slot = idle
            logger.info(
                "分配到槽位 %d（%s），会话=%s，租户=%s，类型=%s",
                slot.index, slot.container_name, session_id, tenant_id, session_type,
            )

            # 技能分发：必须在 /activate 之前完成（oh 启动即扫描技能目录）。
            # 池容器不挂 /skills 全量源，由 backend 打包注入；失败仅告警不
            # 阻断激活（技能缺失时 oh 仍可运行，与既有行为一致）。
            if skill_names:
                try:
                    await put_skills(self._docker, slot.container_name, skill_names)
                except Exception as exc:
                    logger.warning(
                        "技能分发失败（槽位 %d，sid=%s）：%s", slot.index, session_id, exc,
                    )

            try:
                body = {
                    "session_id": session_id,
                    "tenant_id": tenant_id,
                    "session_type": session_type,
                    "extra_args": extra_args or [],
                    "env_vars": env_vars or {},
                }
                async with self._session.post(  # type: ignore[union-attr]
                    f"{slot.control_url}/activate",
                    json=body,
                    timeout=aiohttp.ClientTimeout(total=60),
                ) as resp:
                    if resp.status != 200:
                        text = await resp.text()
                        raise RuntimeError(f"Agent 激活失败：{resp.status} {text}")
                    data = await resp.json()
                    logger.info("Agent %s 已激活会话 %s：%s", slot.container_name, session_id, data)

                slot.session_id = session_id
                slot.tenant_id = tenant_id
                slot.session_type = session_type
                slot.state = PoolSlotState.ACTIVE
                return slot

            except asyncio.CancelledError:
                # 认领后（ASSIGNING）到成功前的取消路径必须归还槽位，
                # 否则槽位永久卡在 ASSIGNING，既不可 acquire 也不可 release。
                slot.state = PoolSlotState.IDLE
                raise
            except Exception as exc:
                # 激活失败后超时前继续尝试其他空闲槽位，而不是立即抛错让
                # 会话创建失败。但**不能直接把槽位退回 IDLE 复用** —— /activate
                # 可能「半成功」（容器内 oh 已起，仅 HTTP 超时 / 5xx），复用会让
                # 下一个会话跑在上一会话残留的 oh 进程与数据上（跨会话串扰）。
                # 与 release 的失败路径保持一致：重建容器；重建也失败则标
                # DEGRADED 等待恢复（不会进入可分配集合）。
                # 注意：此分支必须位于 CancelledError 之后——若用
                # except BaseException 兜底会把 Exception 一并吞掉，
                # 本重试逻辑成为死代码（异常直接上抛，会话创建失败）。
                last_error = exc
                logger.error(
                    "槽位 %d 激活失败，重建容器后继续尝试其他槽位",
                    slot.index, exc_info=True,
                )
                try:
                    await self._remove_container(slot)
                    await self._create_container(slot)
                    slot.state = PoolSlotState.IDLE
                except Exception as rebuild_exc:
                    logger.error("槽位 %d 重建失败：%s", slot.index, rebuild_exc)
                    slot.state = PoolSlotState.DEGRADED
                if asyncio.get_event_loop().time() >= deadline:
                    raise last_error

    async def release(self, slot_index: int, timeout: float = 60.0) -> None:
        """归还容器到池中（保存到 MinIO → 重置）。"""
        slot = self._slots[slot_index]
        if slot.state != PoolSlotState.ACTIVE:
            logger.warning("槽位 %d 非 ACTIVE 状态（%s），跳过归还", slot_index, slot.state)
            return

        logger.info("归还槽位 %d，会话=%s", slot_index, slot.session_id)
        slot.state = PoolSlotState.RESETTING

        reset_ok = False
        try:
            async with self._session.post(  # type: ignore[union-attr]
                f"{slot.control_url}/deactivate",
                json={},
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                if resp.status != 200:
                    text = await resp.text()
                    logger.warning("Agent deactivate 返回 %d：%s", resp.status, text)
                else:
                    reset_ok = True
                    logger.info("槽位 %d 已停用", slot_index)

        except Exception as exc:
            logger.error("停用槽位 %d 失败：%s", slot_index, exc)
            try:
                async with self._session.post(  # type: ignore[union-attr]
                    f"{slot.control_url}/reset",
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    reset_ok = resp.status == 200
            except Exception:
                pass
        finally:
            slot.session_id = None
            slot.tenant_id = None
            slot.session_type = None
            # 技能清理：会话结束清空容器技能目录，空闲池容器不残留任何技能
            #（下次会话激活由 backend 重新分发；失败不阻断归还流程）。
            try:
                await clear_skills(self._docker, slot.container_name)
            except Exception as exc:
                logger.warning("槽位 %d 技能清理失败：%s", slot_index, exc)
            if not reset_ok:
                # 停用与重置均失败：容器内可能仍残留上一会话的 oh 进程
                # 与数据，绝不能直接回 IDLE 复用 —— 重建容器；仍失败则
                # 标记 DEGRADED 等待人工/下次启动恢复。
                logger.warning("槽位 %d 停用与重置均失败，重建容器", slot_index)
                try:
                    await self._remove_container(slot)
                    await self._create_container(slot)
                except Exception as exc:
                    logger.error("槽位 %d 重建失败：%s", slot_index, exc)
                    slot.state = PoolSlotState.DEGRADED
            else:
                slot.state = PoolSlotState.IDLE
                logger.info("槽位 %d 回到 IDLE", slot_index)

    # ── 查询 ────────────────────────────────────────────────────────────

    def get_slot(self, slot_index: int) -> Optional[PoolSlot]:
        """按索引取槽位（越界 / 未初始化返回 None）。"""
        if 0 <= slot_index < len(self._slots):
            return self._slots[slot_index]
        return None

    async def get_status(self) -> dict[str, Any]:
        """返回池健康概要。"""
        return {
            "total_slots": self._size,
            "idle": sum(1 for s in self._slots if s.state == PoolSlotState.IDLE),
            "active": sum(1 for s in self._slots if s.state == PoolSlotState.ACTIVE),
            "assigning": sum(1 for s in self._slots if s.state == PoolSlotState.ASSIGNING),
            "resetting": sum(1 for s in self._slots if s.state == PoolSlotState.RESETTING),
            "degraded": sum(1 for s in self._slots if s.state == PoolSlotState.DEGRADED),
            "slots": [
                {
                    "index": s.index,
                    "container_name": s.container_name,
                    "state": s.state.value,
                    "session_id": s.session_id,
                    "tenant_id": s.tenant_id,
                    "session_type": s.session_type,
                    "control_port": s.control_port,
                    "ws_port": s.ws_port,
                }
                for s in self._slots
            ],
        }

    async def get_session_slot(self, session_id: str) -> Optional[PoolSlot]:
        """查找某个会话所在的槽位。"""
        for s in self._slots:
            if s.state == PoolSlotState.ACTIVE and s.session_id == session_id:
                return s
        return None

    def id_to_index(self, session_id: str) -> Optional[int]:
        """根据 session_id 映射到槽位索引。"""
        for s in self._slots:
            if s.state == PoolSlotState.ACTIVE and s.session_id == session_id:
                return s.index
        return None

    async def set_model(self, slot_index: int, model: str) -> None:
        """通知容器按目标模型重写 settings.json（多网关热切换）。

        容器侧**不重启 oh**：只按 MODEL_GATEWAYS 注册表把 settings.json 的
        当前 profile（base_url/api_format/default_model/last_model）与凭据写成
        目标模型那一套；随后的 /model 命令会触发 oh 进程内重建 API 客户端
        （OpenHarness ui/runtime.py::refresh_runtime_client），因此跨网关切换
        无需 teardown + rehydrate。

        按**槽位索引**定位（与 release 同构）：槽位登记的是派生会话 id
        （``{db_sid}-{sha1[:12]}``，见 runtime.factory.derive_session_id），
        而调用方持有的是 DB 会话 id，用 id 查找永远对不上。

        失败（索引越界 / 容器不可达 / 模型未知）抛 RuntimeError，由调用方
        （session/turn.py::_model_switch_body）回退到重建路径兜底。
        """
        if not 0 <= slot_index < len(self._slots):
            raise RuntimeError(f"槽位索引越界：{slot_index}")
        slot = self._slots[slot_index]
        if slot.state != PoolSlotState.ACTIVE:
            raise RuntimeError(f"槽位 {slot_index} 非 ACTIVE（{slot.state}），无法切换网关")
        async with self._session.post(  # type: ignore[union-attr]
            f"{slot.control_url}/model-gateway",
            json={"model": model},
            timeout=aiohttp.ClientTimeout(total=30),
        ) as resp:
            if resp.status != 200:
                text = await resp.text()
                raise RuntimeError(f"容器网关切换失败：{resp.status} {text}")
        logger.info("已通知容器 %s 切换网关：模型=%s", slot.container_name, model)

    async def push_api_key(self, api_key: str, models: list[str]) -> dict[str, list[str]]:
        """向所有预暖容器推送新 Key（API Key 热更新）。

        容器侧只重写 credentials.json / settings.json，不重启 oh；正在运行的
        轮次由客户端 resolver 在下一次请求自动换 Key。逐个容器独立处理：
        单个容器不可达不影响其余槽位，失败清单由调用方决定是否退避重试。
        """
        result: dict[str, list[str]] = {"succeeded": [], "failed": []}
        if self._session is None:
            result["failed"] = [s.container_name for s in self._slots]
            return result
        for slot in self._slots:
            try:
                async with self._session.post(  # type: ignore[union-attr]
                    f"{slot.control_url}/apikey",
                    json={"api_key": api_key, "models": models},
                    timeout=aiohttp.ClientTimeout(total=30),
                ) as resp:
                    if resp.status != 200:
                        text = await resp.text()
                        raise RuntimeError(f"{resp.status} {text}")
                result["succeeded"].append(slot.container_name)
            except Exception as exc:
                logger.warning("容器 %s API Key 推送失败：%s", slot.container_name, exc)
                result["failed"].append(slot.container_name)
        return result


# ── 单例 ────────────────────────────────────────────────────────────────

_warm_pool: Optional[WarmPool] = None


async def get_warm_pool() -> WarmPool:
    """获取全局预暖池单例（延迟初始化）。"""
    global _warm_pool
    if _warm_pool is None:
        _warm_pool = WarmPool()
        await _warm_pool.initialize()
    return _warm_pool
