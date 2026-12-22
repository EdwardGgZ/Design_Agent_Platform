"""容器代理（Pool Agent）—— 预暖池内每个容器执行的轻量服务。

职责
  - 管理 oh（openhands）子进程生命周期
  - 激活会话时从 MinIO 按 session_type 拉取对应存档（委托 skills 模块）
  - 停用会话时按 session_type 推送存档到 MinIO（委托 skills 模块）
  - WebSocket 双向转发（控制端口 ↔ oh 的 stdin/stdout）
  - 会话结束重置容器到初始状态

部署方式
  每个预暖容器内以独立进程运行，监听控制端口 + WS 端口。
  后端父进程通过 HTTP（控制端口）和 WebSocket（WS 端口）与之通信。

存档策略（按会话类型，委托 skills 模块实现）:
  design-taste-frontend → project.tar.gz  （全工程，排除 node_modules/）
  drawio-skill          → diagrams.tar.gz （仅 .drawio / .png / .svg）
  hyperframes           → project.tar.gz  （全工程，排除 node_modules/）
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import signal
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from minio import Minio
from minio.error import S3Error
import uvicorn
from uvicorn import Server as UvicornServer

# ── 常量 ────────────────────────────────────────────────────────────────

logger = logging.getLogger("oh.pool_agent")

MINIO_ENDPOINT = os.getenv("MINIO_ENDPOINT", "minio:9000")
MINIO_ACCESS_KEY = os.getenv("MINIO_ACCESS_KEY", "minioadmin")
MINIO_SECRET_KEY = os.getenv("MINIO_SECRET_KEY", "minioadmin")
MINIO_BUCKET = os.getenv("MINIO_BUCKET", os.getenv("SESSION_MINIO_BUCKET", "design-agent"))
MINIO_PREFIX = os.getenv("MINIO_PREFIX", os.getenv("SESSION_MINIO_PREFIX", ""))
MINIO_SECURE = os.getenv("MINIO_SECURE", "false").lower() in ("1", "true", "yes")

WORKSPACE_ROOT = Path(os.getenv("WORKSPACE_ROOT", "/workspaces"))

CONTROL_PORT = int(os.getenv("CONTROL_PORT", "9000"))
WS_PORT = int(os.getenv("WS_PORT", "9200"))

# ── 全局状态 ────────────────────────────────────────────────────────────

_pod_state: dict = {
    # 池控制面协议字段（admission 透传的 login_name；注入 oh 时映射为 OH_TENANT_ID）
    "tenant_id": "",
    "session_id": "",
    "session_type": "",
    "active": False,
}
_oh_proc: Optional[asyncio.subprocess.Process] = None  # type: ignore[type-arg]
_active_lock = asyncio.Lock()
_ws_clients: list[WebSocket] = []
_stdout_task: Optional[asyncio.Task[None]] = None
_buffered_stdout: list[bytes] = []
_buffered_stdout_max = 500
# oh stdout 单行读取上限：asyncio StreamReader 默认 limit=64KB，oh 在 write_file
# 等大内容工具后会在单行内回显大块数据（>64KB 且无换行符）时抛
# "Separator is not found, and chunk exceed the limit" → 读取器崩溃 → 误判
# 进程退出 → 后端 turn_error。调大上限并防御性恢复（见 _buffer_stdout）。
_OH_STDOUT_LIMIT = 64 * 1024 * 1024  # 64MB
# 需求文档同步包大小上限（源文件可能多份 10MB 文档，放宽到 256MB）
_MAX_REQ_SYNC_BYTES = 256 * 1024 * 1024
# 会话 id 与用户标识白名单。注意 `tenant_id` 只是池控制面协议的**字段名**，
# 其值就是 backend 的 `login_name`（admission.py 以 tenant_id=login_name 透传，
# tenant 维度已随 tenant 层移除）。两者都会参与拼接容器内路径（工作区目录、
# `_reset_requirement_docs` 的 shutil.rmtree 目标、oh 的 --cwd）与 MinIO 对象
# 键。必须拒绝 `..`、路径分隔符与绝对路径，否则可越界删除/写入容器内任意目录
# （控制端口在 pool 网络内可达）。
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
# 主动停用标志：_stop_oh 置位后，stdout EOF 不广播退出码、不关闭 WS
#（正常停用场景退出码无诊断价值，避免噪音）
_stopping = False
# API Key 热更新：backend 推送的 Key 按模型名覆盖容器注册表（进程内，不重启容器）。
# oh 客户端每次请求前重读 credentials.json，因此写盘即生效。
_hot_api_keys: dict[str, str] = {}


# ── MinIO 工具函数 ──────────────────────────────────────────────────────

def _get_minio() -> Minio:
    """创建 MinIO 客户端；确保存档 Bucket 存在。

    服务重启（尤其删除 data 重建）后 MinIO 全新，若仅靠 backend 侧惰性
    ensure（首次 deactivate 才建桶），池容器存档会先于建桶执行 → put_object
    抛 NoSuchBucket → 整个 _save_to_minio 中断，会话快照未存档、恢复失败。
    因此每次取客户端时同步保证 bucket 存在（make_bucket 幂等，并发竞态
    由 except 兜底）。
    """
    client = Minio(
        MINIO_ENDPOINT,
        access_key=MINIO_ACCESS_KEY,
        secret_key=MINIO_SECRET_KEY,
        secure=MINIO_SECURE,
    )
    try:
        if not client.bucket_exists(MINIO_BUCKET):
            client.make_bucket(MINIO_BUCKET)
            logger.info("已创建 MinIO Bucket: %s", MINIO_BUCKET)
    except Exception as exc:
        logger.warning("MinIO Bucket 检查失败（%s），继续运行", exc)
    return client


def _workspace_module(session_type: str) -> str:
    """按会话类型解析技能模块目录名（SkillConfig.workspace_base_name）。

    模块隔离：工作区目录与 MinIO 存档 key 均按模块分层，
    不同技能模块（页面设计/流程图/视频）互不混放。
    """
    try:
        from app.plugins.registry import get_skill_config

        return get_skill_config(session_type).workspace_base_name
    except Exception:
        return "workspace"


def _session_key(
    login_name: str, session_id: str, filename: str, module: str = "workspace",
) -> str:
    """构建 MinIO 对象 Key（按技能模块分层）。

    首段是**用户维度**：值即 backend 的 login_name（池控制面协议里该字段叫
    tenant_id，见 admission.py 的 ``tenant_id=login_name`` 透传）。调用方一律
    位置传参，故此处按真实语义命名。
    """
    base = f"{login_name}/{module}/{session_id}/{filename}"
    return f"{MINIO_PREFIX}/{base}" if MINIO_PREFIX else base


def _session_state_dir(session_id: str, module: str = "workspace") -> Path:
    """容器内 oh 会话快照目录（与 openharness 的 get_project_session_dir 一致）。

    快照文件 session-{sid}.json / latest.json 按 cwd 路径哈希组织，目录名
    为 {cwd.name}-{sha1(cwd)[:12]}。必须复用 oh 自身的函数计算，保证
    --resume 恢复时能命中同一目录（后端 derive_session_id 同源）。
    模块隔离：cwd 为 WORKSPACE_ROOT/{module}/{session_id}。
    """
    from openharness.services.session_storage import get_project_session_dir

    return get_project_session_dir(WORKSPACE_ROOT / module / session_id)



# ── oh 进程管理 ─────────────────────────────────────────────────────────


def _resolve_system_prompt(args: list[str]) -> list[str]:
    """把 --append-system-prompt 转换为 --system-prompt（backend 模式兼容）。

    openharness 的 --backend-only 主流程（run_repl → run_backend_host）不接收
    --append-system-prompt 参数，CLI 解析后静默丢弃 —— 技能身份提示词从未进入
    系统提示词（模型仍以底层平台身份自居）。改用 --system-prompt 全量替换：
    值为容器内默认基础提示词 + 技能提示词，与 append 语义等价（护栏紧跟
    基础提示词之后，最终提示词仍会追加 Environment/Reasoning/Skills 等段）。
    """
    # 收集所有 --append-system-prompt 的值并合并（可能叠加多个护栏），
    # 其余参数原样保留。
    appended_parts: list[str] = []
    rest: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--append-system-prompt" and i + 1 < len(args):
            appended_parts.append(args[i + 1])
            i += 2
        else:
            rest.append(args[i])
            i += 1
    if not appended_parts:
        return args
    appended = "\n\n".join(p for p in appended_parts if p)
    base = ""
    try:
        from openharness.prompts.system_prompt import _BASE_SYSTEM_PROMPT

        base = _BASE_SYSTEM_PROMPT
    except ImportError:
        # 无 openharness 的环境（网关后端仅透传 extra_args）：退化为仅技能提示词
        base = ""
    # 剥离基础提示词开头的固定平台身份（"You are OpenHarness..."），避免与
    # 技能角色护栏直接冲突——模型更易遵循首个出现的身份描述。
    _PLATFORM_IDENTITY = "You are OpenHarness, an open-source AI coding assistant CLI."
    if base.startswith(_PLATFORM_IDENTITY):
        base = (
            "You are an AI assistant working inside the OpenHarness platform."
            + base[len(_PLATFORM_IDENTITY):]
        )
    return rest + ["--system-prompt", f"{base}\n\n{appended}".strip()]


async def _start_oh(
    # login_name：用户维度（池协议字段名为 tenant_id，值相同）
    session_id: str, login_name: str, session_type: str,
    llm_config: Optional[dict] = None,
    env_vars: Optional[dict] = None,
    extra_args: Optional[list[str]] = None,
    resume: bool = False,
    resume_session_id: Optional[str] = None,
) -> None:
    """启动 oh 子进程，设置工作目录和工作空间环境变量。

    resume_session_id：存档内回读的 oh 真实会话 id（_restore_session_snapshot
    返回）。--resume 用真实 id 精确命中 session-{id}.json；不注入
    OH_SESSION_ID——会话 id 由 oh 自身产生，platform 侧回读跟随，保证
    保存/恢复永远一致，无需依赖 OpenHarness 版本特性。
    """
    global _oh_proc, _stdout_task, _stopping
    # 新生命周期开始：复位主动停用标志，使意外退出时能广播诊断/EOF
    _stopping = False
    cwd = str(WORKSPACE_ROOT / _workspace_module(session_type) / session_id)
    env = os.environ.copy()
    # OH_TENANT_ID 是 oh 侧的环境变量名（协议契约，保留），值即 login_name
    env["OH_TENANT_ID"] = login_name
    env["OH_SESSION_TYPE"] = session_type
    env["OH_CWD"] = cwd

    if llm_config:
        env.update(_flatten_llm_env(llm_config))
    if env_vars:
        # 后端经 /activate 注入的 env_vars（OPENAI_API_KEY 等 provider 凭据），
        # 缺少时 oh 无法解析凭据，启动后不会发出 ready 事件。
        # 过滤配置/数据目录重定向（OPENHARNESS_CONFIG_DIR / OPENHARNESS_DATA_DIR）：
        # 那是本地进程模式（多用户共享后端容器）的隔离手段，指向后端容器的
        # /tenants 路径；池容器里该目录为空，oh 会据此写快照 / 找快照，
        # 导致 --resume 报 "Session not found"。池容器用默认 ~/.openharness：
        # settings.json 由 _write_oh_settings 生成，快照由方案 A 归档/恢复。
        env.update({
            k: str(v) for k, v in env_vars.items()
            if k not in ("OPENHARNESS_CONFIG_DIR", "OPENHARNESS_DATA_DIR")
        })

    # 与本地进程后端（app/runtime/process.py build_command）保持一致：
    # 使用 openharness-ai 提供的 oh CLI（--backend-only），而非 python -m openhands.cli。
    # 直接运行真实二进制（默认 /opt/venv/bin/oh，可由 OPENHARNESS_BIN 覆盖）：
    # 技能由 backend 侧分发（pool.skills.put_archive 在 /activate 前注入），
    # permission-mode 由本处注入。
    openharness_bin = os.getenv("OPENHARNESS_BIN", "/opt/venv/bin/oh")
    permission_mode = os.getenv("OPENHARNESS_PERMISSION_MODE", "full_auto")
    args = [
        openharness_bin,
        "--backend-only",
        "--cwd", cwd,
        "--permission-mode", permission_mode,
    ]
    api_key = os.getenv("AGENT_API_KEY")
    if api_key:
        args += ["--api-key", api_key]
    if resume and (resume_session_id or session_id):
        # 仅当从存档恢复时使用 --resume；全新会话传 --resume 会让
        # oh 因“Session not found”直接退出（无 ready 事件）。
        # 恢复 ID 优先用存档内回读的真实会话 id（oh 自身产生的随机 id，
        # 存于 latest.json / session-*.json）：与快照精确对应，原生命中；
        # 无法回读时退化为平台 derive id（可能 miss 旧随机快照）。
        args += ["--resume", resume_session_id or session_id]
    # settings 模式（backend 下发 MODEL_GATEWAYS）：网关与模型由容器 settings.json
    # 承载 —— 先按本次会话的 --model 重写配置（会话激活即「按需重写文件」），再把
    # 网关/模型参数从透传参数中剥离。剥离是必须的：CLI 覆盖会经 oh 的
    # merge_cli_overrides 写回当前 profile，把文件里的目标网关压回启动值
    # （表现为「切了没生效 / 请求打到旧网关」）。
    raw_args = list(extra_args or [])
    if _parse_model_gateways():
        _write_oh_settings(_flag_value(raw_args, "--model"))
        raw_args = _strip_gateway_args(raw_args)
    if raw_args:
        # 与本地进程后端一致：--model/--base-url/--api-key/--api-format 等
        # 网关参数由后端合并注入（app/session/supervisor.py::_apply_model_gateway）
        # backend 模式不支持 --append-system-prompt（oh CLI 解析后丢弃），
        # 这里转换为 --system-prompt 全量替换（默认基础提示词 + 技能提示词）。
        args += list(_resolve_system_prompt(raw_args))
    logger.info("启动 oh 子进程: %s (cwd=%s)", args, cwd)

    _oh_proc = await asyncio.create_subprocess_exec(
        *args,
        cwd=cwd,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        # stderr 合并到 stdout：oh 的崩溃 traceback 才会进入 WS 广播与
        # 后端会话日志；独立 PIPE 且无读取方时，traceback 会永久丢失在
        # 管道缓冲区（进程静默退出原因无法排查），缓冲满时还会阻塞 oh。
        stderr=asyncio.subprocess.STDOUT,
        # 关键：默认 limit=64KB，oh 单行回显大内容（write_file 等）会抛
        # "Separator is not found, and chunk exceed the limit" 导致读取器
        # 崩溃、误判进程退出。调大至 64MB。
        limit=_OH_STDOUT_LIMIT,
    )
    _stdout_task = asyncio.create_task(_buffer_stdout())
    logger.info("oh 子进程已启动 (pid=%d)", _oh_proc.pid)


async def _stop_oh() -> None:
    """优雅终止 oh 子进程（SIGTERM → 10 秒 → SIGKILL）。"""
    global _oh_proc, _stdout_task, _buffered_stdout, _stopping

    _stopping = True
    if _stdout_task and not _stdout_task.done():
        _stdout_task.cancel()
        try:
            await _stdout_task
        except asyncio.CancelledError:
            pass
    _stdout_task = None

    if _oh_proc and _oh_proc.returncode is None:
        logger.info("终止 oh (pid=%d)", _oh_proc.pid)
        try:
            _oh_proc.send_signal(signal.SIGTERM)
            await asyncio.wait_for(_oh_proc.wait(), timeout=10)
        except asyncio.TimeoutError:
            logger.warning("强制杀死 oh (pid=%d)", _oh_proc.pid)
            _oh_proc.kill()
            await _oh_proc.wait()
    _oh_proc = None

    # 清空 stdout 缓冲：否则下一个会话的 WS 客户端连接时会
    # 回放上一会话未消费的 stdout（会话记忆泄漏）
    _buffered_stdout = []


async def _reset_oh_cwd(session_id: str, session_type: str = "") -> None:
    """清理工作空间目录，恢复容器到干净状态。

    - 删除 module 工作区根下所有历史会话目录：池容器同一时刻只服务
      一个会话，停用/重置时 module 下残留的都是已结束会话的陈旧目录
      （目录名 {sid}-{sha1[:12]}，与宿主机 cwd 纯 {sid} 命名不一致，
      宿主机 close() 的 rmtree 删不到它们），一并清理避免空目录堆积。
    - 不再重建空目录：新会话 activate 时由 workspace_dir.mkdir 重建
      （agent.py activate 流程），避免留下"内容已清、空目录残留"。
    """
    module = _workspace_module(session_type) if session_type else "workspace"
    module_root = WORKSPACE_ROOT / module
    if not module_root.exists():
        return
    try:
        for child in module_root.iterdir():
            if child.name == "requirement-docs":
                # 共享目录：由 _reset_requirement_docs 单独管理，不在此清
                continue
            if child.is_dir():
                await asyncio.to_thread(shutil.rmtree, child, ignore_errors=True)
    except Exception as exc:
        logger.warning("清理工作区失败: %s", exc)


async def _reset_requirement_docs(session_id: str, session_type: str = "") -> None:
    """清理容器私有需求文档副本（工作区外，仅本容器可见）。

    会话停用/重置、新会话激活前均清理，确保容器不残留上一会话的需求文档；
    需求文档持久化以 MinIO 会话存档（requirement-docs.tar.gz）为准，
    此处仅容器内运行时副本，可随时从存档恢复。
    """
    module = _workspace_module(session_type) if session_type else "workspace"
    req_dir = WORKSPACE_ROOT / module / "requirement-docs" / session_id
    if req_dir.exists():
        await asyncio.to_thread(shutil.rmtree, req_dir, ignore_errors=True)


def _flatten_llm_env(llm_config: dict) -> dict:
    """将 LLM 配置展平为 ``LLM_API_KEY``, ``LLM_MODEL`` 等环境变量。"""
    env = {}
    mapping = {
        "api_key": "LLM_API_KEY",
        "base_url": "LLM_BASE_URL",
        "model": "LLM_MODEL",
    }
    for key, env_key in mapping.items():
        if key in llm_config:
            env[env_key] = str(llm_config[key])
    if "provider" in llm_config:
        env["LLM_PROVIDER"] = str(llm_config["provider"])
    return env


# ── stdout 缓冲 / WebSocket 广播 ─────────────────────────────────────────

async def _buffer_stdout() -> None:
    """单一读取器：从 oh stdout 读取，有 WS 客户端时广播，否则缓冲。

    oh 退出（stdout EOF）时向 WS 客户端广播退出码诊断行并主动关闭
    连接 —— 否则后端 bridge 永远等不到 EOF 哨兵，turn 无限期卡在
    RUNNING（直到 turn_timeout 才报超时），用户侧表现为"会话卡住"。
    """
    global _buffered_stdout
    if not _oh_proc or not _oh_proc.stdout:
        return
    try:
        while True:
            try:
                line = await _oh_proc.stdout.readline()
            except (asyncio.LimitOverrunError, ValueError) as exc:
                # 单行超限（readline 在 limit 内找不到 \n）：流内数据仍保留在
                # 内部 buffer，全部取出广播/缓冲后 continue 回到逐行读 ——
                # 避免读取器崩溃被误判为 oh 进程退出（write_file 大内容回显 →
                # "Separator is not found" → EOF 假象）。
                logger.warning(
                    "oh stdout 单行超过 limit=%d，flush 剩余缓冲后继续读取: %s",
                    _OH_STDOUT_LIMIT, exc,
                )
                if _oh_proc.stdout is None:
                    break
                rest = await _oh_proc.stdout.read(_OH_STDOUT_LIMIT)
                if not rest:
                    break
                if _ws_clients:
                    await _broadcast_stdout(rest)
                else:
                    _buffered_stdout.append(rest)
                    if len(_buffered_stdout) > _buffered_stdout_max:
                        _buffered_stdout = _buffered_stdout[-_buffered_stdout_max:]
                continue
            if not line:
                break
            if _ws_clients:
                await _broadcast_stdout(line)
            else:
                _buffered_stdout.append(line)
                if len(_buffered_stdout) > _buffered_stdout_max:
                    _buffered_stdout = _buffered_stdout[-_buffered_stdout_max:]
    except asyncio.CancelledError:
        logger.info("oh stdout 读取器已取消（会话收尾）")
    except Exception as exc:  # noqa: BLE001
        # 广播失败等异常不应静默吞掉：无广播则后端永远等不到 EOF 终止哨兵，
        # turn 卡 RUNNING 直到超时，且会掩盖真正的崩溃原因。
        logger.warning("oh stdout 读取器异常（EOF 前）: %s", exc)
    finally:
        if not _stopping:
            # 意外退出：广播退出码（后端写入会话日志并实时推送），
            # 然后关闭全部 WS 连接传播 EOF —— 后端立即终结轮次。
            code = None
            alive_after_eof = False
            if _oh_proc is not None:
                try:
                    # 同步真实退出码：asyncio 的 returncode 在 stdout EOF
                    # 后可能尚未填充（读取协程先于 wait 完成），先 wait 再读。
                    await asyncio.wait_for(_oh_proc.wait(), timeout=5.0)
                except (asyncio.TimeoutError, Exception):
                    pass
                code = _oh_proc.returncode
                if code is None and _oh_proc.pid:
                    # wait 超时且进程对象仍存活：区分「stdout 句柄被关闭但事件
                    # 循环仍运行（exit=None 之谜）」与进程已退出。僵尸进程在
                    # wait 时即可被收割（不会超时），故此处 kill(pid,0) 成功
                    # 即代表进程真实仍在运行 —— 事件循环冻结或句柄关闭假象。
                    try:
                        os.kill(_oh_proc.pid, 0)
                        alive_after_eof = True
                    except (ProcessLookupError, PermissionError):
                        pass
            client_count = len(_ws_clients)
            # 真实退出码兜底：returncode 未填充/进程已消失时广播 -1 而非
            # "None" —— 否则 bridge 的 `exit code=(-?\d+)` 正则匹配不上，
            # 后端误报 "exit=0"（看似正常退出），掩盖真正的启动失败原因。
            exit_code = code if code is not None else -1
            # 无 WS 客户端（oh 在 platform 连接注册前就退出）时无法广播，
            # 至少记录到 pod 状态，供 /state 与后续诊断查询。
            _pod_state["last_oh_exit"] = {
                "exit_code": exit_code,
                "alive_after_eof": alive_after_eof,
                "ts": int(time.time()),
            }
            if _ws_clients:
                try:
                    await _broadcast_stdout(
                        (
                            f"[pool-agent] oh 子进程已退出 "
                            f"(exit code={exit_code}, alive_after_eof={alive_after_eof})"
                        ).encode()
                    )
                except Exception:
                    pass
                for ws in list(_ws_clients):
                    try:
                        await ws.close(code=1011, reason=f"oh exited ({code})")
                    except Exception:
                        pass
                _ws_clients.clear()
            logger.warning(
                "oh 子进程退出（exit=%s, alive_after_eof=%s），已向 %d 个 WS 客户端传播 EOF",
                exit_code, alive_after_eof, client_count,
            )


async def _broadcast_stdout(data: bytes) -> None:
    """向所有已连接 WS 客户端广播 stdout 数据（TEXT 帧，与后端行协议一致）。"""
    # 与本地子进程读取一致：decode + 去掉行尾换行（app/runtime/process.py）
    text = data.decode("utf-8", errors="replace").rstrip("\r\n")
    dead: list[WebSocket] = []
    for ws in _ws_clients:
        try:
            await ws.send_text(text)
        except Exception:
            dead.append(ws)
    for ws in dead:
        _ws_clients.remove(ws)


# ── 存档管理（委托 skills 模块）─────────────────────────────────────────

async def _save_to_minio(
    session_id: str, login_name: str, session_type: str
) -> list[str]:
    """按 session_type 委托对应技能归档器保存工作产物到 MinIO。

    返回**失败的归档阶段名**列表（空列表 = 全部成功）。四段（产物 /
    metadata / 需求文档 / 会话快照）各自独立捕获异常，任一失败都记入返回值：
    调用方据此决定是否返回 5xx 让 manager 走「重建容器」分支，避免归档失败
    被当作停用成功而静默复用容器。
    """
    from app.plugins.registry import get_skill_archiver

    failed: list[str] = []
    client = _get_minio()
    module = _workspace_module(session_type)
    base = f"{login_name}/{module}/{session_id}"
    prefix = f"{MINIO_PREFIX}/{base}" if MINIO_PREFIX else base
    workspace_dir = WORKSPACE_ROOT / module / session_id

    try:
        archiver_cls = get_skill_archiver(session_type)
        # 跳过模式用空集合（容器内用 _should_skip 等价逻辑由 archiver 内部处理）
        skip_patterns = _get_skip_patterns()
        files = archiver_cls.collect_files(workspace_dir, skip_patterns)

        if files:
            buf = archiver_cls.create_archive(files)
            key = f"{prefix}/{archiver_cls.ARCHIVE_NAME}"
            client.put_object(MINIO_BUCKET, key, buf, length=buf.getbuffer().nbytes)
            logger.info("已保存 %s 存档（%d 文件）: %s", session_type, len(files), key)
        else:
            logger.info("会话 %s（%s）无产物文件可归档", session_id, session_type)
    except Exception as exc:
        logger.error("存档保存失败（%s/%s）: %s", session_id, session_type, exc)

    # 始终保存元数据（独立 try/except：写入失败不阻断后续需求文档与会话
    # 快照存档——快照是恢复对话记忆的唯一来源，必须兜住）
    meta = {
        # metadata.json 的字段名是存档格式契约（保留），值即 login_name
        "tenant_id": login_name,
        "sid": session_id,
        "session_type": session_type,
        "deactivated_at": datetime.now(timezone.utc).isoformat(),
    }
    meta_bytes = json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8")
    try:
        client.put_object(
            MINIO_BUCKET, f"{prefix}/metadata.json",
            BytesIO(meta_bytes), length=len(meta_bytes),
            content_type="application/json",
        )
        logger.info("已保存会话元数据：%s", session_id)
    except Exception as exc:
        failed.append("metadata")
        logger.error("会话元数据存档失败（%s）: %s", session_id, exc)

    # 需求文档（源文件 + Agent 解析 .md）随存档一并保存：容器私有副本
    # 持有最新解析产物（提交时 backend → 容器 push 源文件、容器 → backend
    # pull .md），停用时打包上传覆盖 backend 侧（最后写入者为准）。
    try:
        from app.core.document_parser import REQ_DIR_NAME, collect_all_tar

        req_dir = WORKSPACE_ROOT / module / REQ_DIR_NAME / session_id
        data = collect_all_tar(req_dir)
        if data:
            client.put_object(
                MINIO_BUCKET, f"{prefix}/requirement-docs.tar.gz",
                BytesIO(data), length=len(data),
                content_type="application/gzip",
            )
            logger.info("已保存需求文档存档（%d bytes）: %s", len(data), session_id)
        else:
            logger.info("会话 %s 无需求文档可存档", session_id)
    except Exception as exc:
        failed.append("requirement-docs")
        logger.error("需求文档存档失败（%s）: %s", session_id, exc)

    # 会话快照（oh 对话上下文）随存档一并保存（方案 A）：容器重建 / 换
    # 容器后 --resume 仍可恢复对话记忆，消除“必须分回原容器”的亲和性
    # 依赖。上传成功后删除容器内快照，保持容器干净（容器重建即干净的
    # 既有原则）。
    try:
        sdir = _session_state_dir(session_id, module)
        if not sdir.exists() or not any(sdir.iterdir()):
            logger.info("会话 %s 无 oh 快照可存档", session_id)
        else:
            buf = BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                tar.add(str(sdir), arcname=sdir.name)
            buf.seek(0)
            client.put_object(
                MINIO_BUCKET, f"{prefix}/session-state.tar.gz",
                buf, length=buf.getbuffer().nbytes,
            )
            logger.info("已保存会话快照: %s", session_id)
            shutil.rmtree(sdir, ignore_errors=True)
            logger.info("已清理容器内会话快照: %s", session_id)
    except Exception as exc:
        failed.append("session-state")
        logger.error("会话快照存档失败（%s）: %s", session_id, exc)

    return failed


async def _restore_from_minio(
    session_id: str, login_name: str, session_type: str, workspace_dir: Path,
) -> bool:
    """按 session_type 委托对应技能归档器从 MinIO 恢复工作产物。"""
    from app.plugins.registry import SKILL_ARCHIVER_MAP, get_skill_archiver

    client = _get_minio()
    archiver_cls = get_skill_archiver(session_type)
    archive_name = archiver_cls.ARCHIVE_NAME
    module = _workspace_module(session_type)

    try:
        resp = client.get_object(
            MINIO_BUCKET, _session_key(login_name, session_id, archive_name, module),
        )
        data: bytes = resp.read()
        resp.close()
        resp.release_conn()
        if data:
            archiver_cls.extract_archive(data, workspace_dir)
            logger.info("已从 MinIO 恢复 %s 存档 → %s", archive_name, workspace_dir)
            return True
    except S3Error:
        pass

    # 主路径已按该类型的 ARCHIVE_NAME 试过一遍；只有未注册的类型才回退
    # workspace.tar.gz 老格式。用注册表判定而非硬编码名单，新增技能类型
    # （如 design-taste-frontend-edit）无需再改此处。
    if session_type not in SKILL_ARCHIVER_MAP:
        try:
            resp = client.get_object(
                MINIO_BUCKET, _session_key(login_name, session_id, "workspace.tar.gz", module),
            )
            data = resp.read()
            resp.close()
            resp.release_conn()
            if data:
                from app.plugins.frontend import FrontendArchiver
                FrontendArchiver.extract_archive(data, workspace_dir)
                logger.info("已从 workspace.tar.gz 恢复工作空间：%s", session_id)
                return True
        except S3Error:
            pass

    return False


def _read_snapshot_session_id(sdir: Path) -> str | None:
    """读取快照目录里的真实会话 id（oh 自身产生，存于 latest.json / session-*.json）。

    platform 侧派生 id（derive）仅用于工作区目录与存档 key 定位；oh 实际
    保存的会话 id 以快照文件为准。--resume 用该真实 id 可精确命中
    session-{id}.json，无需平台注入 OH_SESSION_ID 或 cli.py 回退兜底。
    """
    try:
        latest = sdir / "latest.json"
        if latest.exists():
            data = json.loads(latest.read_text(encoding="utf-8"))
            sid = data.get("session_id")
            if sid:
                return str(sid)
        for f in sorted(sdir.glob("session-*.json")):
            name = f.name
            if name.startswith("session-") and name.endswith(".json"):
                return name[len("session-"):-len(".json")]
    except Exception as exc:
        logger.warning("读取快照真实 session_id 失败: %s", exc)
    return None


async def _restore_session_snapshot(
    session_id: str, login_name: str, module: str = "workspace",
) -> tuple[bool, str | None]:
    """从 MinIO 恢复 oh 会话快照（--resume 依赖，方案 A）。

    必须独立于产物恢复：_restore_from_minio 在产物存档存在时提前
    return，快照恢复若附在其后会被短路——快照缺失时容器内 --resume
    会因 "Session not found" 直接退出（无 ready 事件，恢复失败）。

    返回 (是否恢复成功, 快照真实 session_id)：后者供 _start_oh 的
    --resume 使用，保证恢复 id 与 oh 实际保存的快照 id 一致。
    """
    try:
        client = _get_minio()
        resp = client.get_object(
            MINIO_BUCKET,
            _session_key(login_name, session_id, "session-state.tar.gz", module),
        )
        data = resp.read()
        resp.close()
        resp.release_conn()
        if not data:
            logger.info("会话 %s 无快照存档可恢复", session_id)
            return False, None
        sdir = _session_state_dir(session_id, module)
        sdir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=BytesIO(data), mode="r:gz") as tar:
            # 安全解压：快照内容来自容器自身，但存档内容可控时直连 extractall
            # 可越界写文件（Zip-Slip）。
            from app.core.document_parser import safe_extractall

            safe_extractall(tar, sdir.parent)
        logger.info("已从 MinIO 恢复会话快照 → %s", sdir)
        return True, _read_snapshot_session_id(sdir)
    except S3Error:
        logger.info("会话 %s 无快照存档（S3 未命中）", session_id)
        return False, None


async def _restore_requirement_docs_from_minio(
    session_id: str, login_name: str, session_type: str,
) -> bool:
    """从 MinIO 恢复需求文档到容器私有副本（与项目一起 stage-in）。

    激活时调用，容器随即拥有本会话的需求文档（源文件 + 解析 .md），
    其他池容器不可见。独立于产物恢复，避免被 _restore_from_minio 的
    提前 return 短路。
    """
    from app.core.document_parser import REQ_DIR_NAME, extract_all_tar

    module = _workspace_module(session_type)
    try:
        client = _get_minio()
        resp = client.get_object(
            MINIO_BUCKET,
            _session_key(login_name, session_id, "requirement-docs.tar.gz", module),
        )
        data: bytes = resp.read()
        resp.close()
        resp.release_conn()
        if not data:
            logger.info("会话 %s 无需求文档存档可恢复", session_id)
            return False
        req_dir = WORKSPACE_ROOT / module / REQ_DIR_NAME / session_id
        await asyncio.to_thread(extract_all_tar, req_dir, data)
        logger.info("已从 MinIO 恢复需求文档 → %s（%d bytes）", req_dir, len(data))
        return True
    except S3Error:
        logger.info("会话 %s 无需求文档存档（S3 未命中）", session_id)
        return False
    except Exception as exc:
        logger.warning("恢复需求文档失败（%s）: %s", session_id, exc)
        return False


def _get_skip_patterns() -> set[str]:
    """获取忽略模式集合。"""
    ignore = os.getenv("WORKSPACE_SYNC_IGNORE", "node_modules,.venv,.git,__pycache__,.DS_Store")
    return set(p.strip() for p in ignore.split(",") if p.strip())


# ── 控制 API（FastAPI）───────────────────────────────────────────────────

def _build_control_app() -> FastAPI:
    """构建容器内控制 API 应用。"""

    app = FastAPI(
        title="Pool Agent",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.get("/health")
    async def _health():
        return {"status": "ok", "pid": os.getpid()}

    @app.get("/state")
    async def _state():
        """查询当前 pod 状态（激活/空闲、会话信息）。"""
        return {
            "active": _pod_state["active"],
            "session_id": _pod_state["session_id"],
            "session_type": _pod_state["session_type"],
            "tenant_id": _pod_state["tenant_id"],
            "last_oh_exit": _pod_state.get("last_oh_exit"),
        }

    @app.post("/activate")
    async def activate(req: Request):
        """激活会话：拉取 MinIO 存档 → 启动 oh 子进程。

        请求体：{tenant_id, session_id, session_type, llm_config?}
        流程：
          1. 从 MinIO 拉取存档（委托 skills 模块）
          2. 启动 oh 子进程
        """
        async with _active_lock:
            if _pod_state["active"]:
                return JSONResponse({"error": "pod already active"}, status_code=409)
            # 防御性清理：IDLE 容器可能残留未终止的 oh 子进程
            # （如上次 deactivate 异常中断），新会话必须启动全新 oh 进程，
            # 否则会读到上一个用户/会话的进程内对话记忆
            await _stop_oh()
            try:
                body = await req.json()
            except Exception:
                return JSONResponse({"error": "invalid json"}, status_code=400)

            tenant_id = body.get("tenant_id", "default")
            session_id = body.get("session_id")
            if not session_id:
                return JSONResponse({"error": "session_id required"}, status_code=400)
            # 路径安全校验（见 _SAFE_ID_RE）：两个标识都会拼进容器内路径与
            # MinIO key，未校验时 `../../..` 可让 _reset_requirement_docs 的
            # rmtree 与 oh 的 --cwd 越界到任意目录。
            if not _SAFE_ID_RE.match(str(session_id)):
                logger.error("拒绝非法 session_id：%r", session_id)
                return JSONResponse({"error": "invalid session_id"}, status_code=400)
            if tenant_id and not _SAFE_ID_RE.match(str(tenant_id)):
                logger.error("拒绝非法 tenant_id：%r", tenant_id)
                return JSONResponse({"error": "invalid tenant_id"}, status_code=400)
            session_type = body.get("session_type", "unknown")
            llm_config = body.get("llm_config")
            env_vars = body.get("env_vars") or {}

            extra_args = body.get("extra_args") or []

            # 第一步：按会话类型恢复存档
            module = _workspace_module(session_type)
            # 防御性清理：新会话激活前清空容器内可能残留的上一会话需求文档
            #（异常中断未走 deactivate 的场景）；需求文档权威副本在 backend，
            # 持久化随 MinIO 存档，激活后从存档 stage-in（见下方恢复调用）。
            await _reset_requirement_docs(session_id, session_type)
            workspace_dir = WORKSPACE_ROOT / module / session_id
            workspace_dir.mkdir(parents=True, exist_ok=True)
            restored = False
            try:
                restored = await _restore_from_minio(
                    session_id, tenant_id, session_type, workspace_dir,
                )
                if restored:
                    logger.info("已恢复会话产物（%s）→ %s", session_type, workspace_dir)
                else:
                    logger.info("无已有存档，创建全新工作空间：%s", workspace_dir)
            except S3Error:
                logger.info("无已有存档，创建全新工作空间：%s", workspace_dir)
            # 会话快照独立恢复（与产物恢复并列，避免被其提前 return 短路）：
            # --resume 需要容器内有对话快照，否则 oh 报 "Session not found"
            # 直接退出（无 ready 事件 → 恢复失败）。
            snapshot_restored, snapshot_sid = await _restore_session_snapshot(
                session_id, tenant_id, module,
            )
            # 需求文档与项目一起 stage-in 到容器私有副本（仅本容器可见）；
            # 注意 _reset_requirement_docs 已在激活前清空该目录，此处覆盖为空。
            await _restore_requirement_docs_from_minio(session_id, tenant_id, session_type)

            # 第二步：启动 oh 子进程（resume 以快照恢复为准：--resume
            # 需要容器内有对话快照，仅有产物存档不足以恢复上下文）
            try:
                await _start_oh(
                    session_id, tenant_id, session_type, llm_config,
                    env_vars=env_vars, extra_args=extra_args, resume=snapshot_restored,
                    resume_session_id=snapshot_sid,
                )
            except ValueError as exc:
                # 模型不在容器 MODEL_GATEWAYS 注册表：拒绝静默错模。
                logger.error("激活失败：%s", exc)
                return JSONResponse({"error": str(exc)}, status_code=500)

            _pod_state.update(
                tenant_id=tenant_id,
                session_id=session_id,
                session_type=session_type,
                active=True,
            )
            logger.info("Pod 已激活：sid=%s type=%s", session_id, session_type)
            return {"status": "activated", "session_id": session_id}

    @app.post("/model-gateway")
    async def model_gateway(req: Request):
        """按目标模型重写 settings.json（多网关热切换，**oh 进程不重启**）。

        仅供 backend 在会话空闲态调用（backend 侧以 live._busy 串行化，见
        session/turn.py::_model_switch_body）：重写后 backend 会下发
        /model <name>，触发 oh 进程内重建 API 客户端
        （ui/runtime.py::refresh_runtime_client），从而切到目标网关。
        返回 409 表示 backend 未启用 settings 模式（未下发注册表），调用方
        应回退到 teardown + rehydrate 重建路径。
        """
        try:
            body = await req.json()
        except Exception:
            return JSONResponse({"error": "invalid json"}, status_code=400)
        model = str(body.get("model") or "").strip()
        if not model:
            return JSONResponse({"error": "model required"}, status_code=400)
        entries = _parse_model_gateways()
        if not entries:
            return JSONResponse(
                {"error": "MODEL_GATEWAYS 未下发（backend 未启用 settings 模式）"},
                status_code=409,
            )
        if not any(e.get("name") == model for e in entries):
            return JSONResponse({"error": f"unknown model: {model}"}, status_code=400)
        _write_oh_settings(model)
        logger.info("已按目标模型重写 settings.json：%s", model)
        return {"status": "ok", "model": model}

    @app.post("/apikey")
    async def apikey(req: Request):
        """热更新 API Key：重写凭据/settings 文件，**oh 进程不重启**。

        请求体：{"api_key": "...", "models": ["name1", ...]}
        models 为空表示覆盖容器注册表全部模型。oh 客户端每次请求前经 resolver
        重读 credentials.json，因此写盘后当前轮次的下一次请求即使用新 Key。
        """
        try:
            body = await req.json()
        except Exception:
            return JSONResponse({"error": "invalid json"}, status_code=400)
        key = str(body.get("api_key") or "").strip()
        if not key:
            return JSONResponse({"error": "api_key required"}, status_code=400)
        entries = _parse_model_gateways()
        if not entries:
            return JSONResponse(
                {"error": "MODEL_GATEWAYS 未下发（backend 未启用 settings 模式）"},
                status_code=409,
            )
        names = [str(e.get("name")) for e in entries]
        requested = [str(m).strip() for m in (body.get("models") or []) if str(m).strip()]
        unknown = [m for m in requested if m not in names]
        if unknown:
            return JSONResponse({"error": f"unknown model: {', '.join(unknown)}"}, status_code=400)
        targets = requested or names
        for name in targets:
            _hot_api_keys[name] = key

        # 保持当前会话使用的模型不变，只刷新其凭据
        current = ""
        try:
            cfg = json.loads(_OH_SETTINGS_PATH.read_text(encoding="utf-8"))
            prof = (cfg.get("profiles") or {}).get(_OH_PROFILE) or {}
            current = str(prof.get("last_model") or prof.get("default_model") or "")
        except Exception:
            pass
        if current not in targets:
            current = targets[0]
        _write_oh_settings(current)
        _write_credentials(key)
        logger.info("已热更新 API Key：模型=%s", ",".join(targets))
        return {"status": "ok", "models": targets}

    @app.post("/deactivate")
    async def deactivate(req: Request):
        """停用会话：保存存档到 MinIO → 终止 oh → 清理工作空间。

        请求体：{}
        流程：
          1. 委托 skills 模块保存工作产物
          2. 关闭 WS 客户端
          3. 终止 oh 子进程
          4. 清理工作空间目录
          5. 重置 pod 状态 → IDLE
        """
        async with _active_lock:
            if not _pod_state["active"]:
                return JSONResponse({"error": "pod not active"}, status_code=409)

            session_id = _pod_state["session_id"]
            tenant_id = _pod_state["tenant_id"]
            session_type = _pod_state["session_type"]

            # 1) 先停 oh（SIGTERM + wait）。必须在归档之前：oh 仍在写工作区与
            #    快照时 tar 会打包到半写状态，随后 rmtree 又删掉尚未落盘的快照，
            #    下次 --resume 恢复出截断记忆或直接失败（用户感知「记忆全丢」）。
            await _stop_oh()

            # 2) 归档。任一段失败即返回 5xx 并保留现场：
            #    manager 侧只在 HTTP 200 时判定 reset_ok=True；返回 5xx 会让它
            #    走「重建容器」分支，而不是复用可能残留上一会话数据的容器。
            #    若失败仍返回 200，归档失败会被当成停用成功，容器被静默复用、
            #    会话内容永久丢失且上层零告警。
            failed_stages = await _save_to_minio(session_id, tenant_id, session_type)
            if failed_stages:
                logger.error(
                    "停用会话 %s 存档失败（阶段=%s），保留现场并上报 5xx",
                    session_id, ",".join(failed_stages),
                )
                return JSONResponse(
                    {
                        "status": "deactivate_failed",
                        "session_id": session_id,
                        "failed_stages": failed_stages,
                        "detail": "存档保存失败",
                    },
                    status_code=500,
                )

            # 3) 归档成功后才清理工作区与容器私有副本
            await _reset_oh_cwd(session_id, session_type)
            await _reset_requirement_docs(session_id, session_type)
            # 配置残留也要清：否则容器回池后，下一个会话靠 settings.json 里上一
            # 会话 /model 留下的 last_model 启动（见 _clear_oh_last_model）。
            _clear_oh_last_model()

            # 关闭所有 WS 连接
            for ws in list(_ws_clients):
                try:
                    await ws.close(code=1000, reason="session deactivated")
                except Exception:
                    pass
            _ws_clients.clear()

            _pod_state.update(tenant_id="", session_id="", session_type="", active=False)
            logger.info("Pod 已停用，恢复初始状态")
            return {"status": "deactivated", "session_id": session_id}

    @app.post("/reset")
    async def reset(req: Request):
        """强制重置容器（紧急恢复）：停用 + 额外安全检查。"""
        async with _active_lock:
            session_id = _pod_state.get("session_id", "unknown")
            tenant_id = _pod_state.get("tenant_id", "unknown")

            # 先停 oh 再归档（与 /deactivate 同因：oh 仍在写工作区/快照时 tar
            # 会打包到半写状态）。/reset 是紧急恢复路径，归档失败不阻断重置
            # —— 重置后容器即为干净态，manager 可安全复用；但必须留痕。
            await _stop_oh()
            if _pod_state["active"]:
                failed_stages = await _save_to_minio(
                    session_id, tenant_id, _pod_state["session_type"]
                )
                if failed_stages:
                    logger.error(
                        "强制重置：存档失败（阶段=%s），继续执行重置",
                        ",".join(failed_stages),
                    )

            await _reset_oh_cwd(session_id, _pod_state.get("session_type", ""))
            await _reset_requirement_docs(session_id, _pod_state.get("session_type", ""))
            _clear_oh_last_model()

            for ws in list(_ws_clients):
                try:
                    await ws.close(code=1012, reason="pod reset")
                except Exception:
                    pass
            _ws_clients.clear()

            _pod_state.update(tenant_id="", session_id="", session_type="", active=False)
            logger.info("Pod 已强制重置")
            return {"status": "reset"}

    @app.post("/requirement-docs/sync")
    async def sync_requirement_docs(req: Request):
        """接收本会话需求文档全量镜像（tar.gz，源文件 + .md）→ 容器私有副本。

        backend 权威目录 → 容器：先清空目录再解压，容器内副本与 backend
        **完全一致**（源文件数量已在上传侧淘汰到上限，.md 集合一并覆盖），
        不再保留容器内旧文件或旧解析产物。仅活跃会话可同步。
        """
        async with _active_lock:
            if not _pod_state["active"]:
                return JSONResponse({"detail": "容器未激活"}, status_code=409)
            session_id = _pod_state["session_id"]
            session_type = _pod_state["session_type"]
        if not session_id:
            return JSONResponse({"detail": "会话未激活"}, status_code=400)

        data = await req.body()
        if not data:
            # 空负载不解释为「清空」：backend 目录为空时不会发起推送
            #（见 app/pool/requirement_docs.reconcile_requirement_docs），
            # 此处拒空可避免误清空容器副本（含 Agent 刚解析出的 .md）。
            return JSONResponse({"detail": "空负载"}, status_code=400)
        if len(data) > _MAX_REQ_SYNC_BYTES:
            return JSONResponse({"detail": "负载过大"}, status_code=413)

        module = _workspace_module(session_type)
        from app.core.document_parser import REQ_DIR_NAME, extract_all_tar

        req_dir = WORKSPACE_ROOT / module / REQ_DIR_NAME / session_id
        # 写入前持锁复核会话未变：body 最长可达 _MAX_REQ_SYNC_BYTES，
        # 「读 body → 再读 _pod_state」的间隙里若发生 deactivate / 换会话，
        # 会把上一会话的 tar 写进新会话目录（跨会话串扰），或 session_id
        # 变空使 req_dir 退化为 module 的 requirement-docs 根（数据错位）。
        # 复核不一致即丢弃本次同步。
        async with _active_lock:
            if not _pod_state["active"] or _pod_state["session_id"] != session_id:
                logger.warning(
                    "会话已变更（当前=%s，本次=%s），丢弃需求文档同步",
                    _pod_state.get("session_id"), session_id,
                )
                return JSONResponse(
                    {"detail": "会话已变更，忽略本次同步"}, status_code=409,
                )
            await asyncio.to_thread(extract_all_tar, req_dir, data)
        logger.info("需求文档已镜像到容器：%s（tar=%d bytes）", req_dir, len(data))
        return {"status": "ok", "session_id": session_id}

    @app.get("/requirement-docs")
    async def dump_requirement_docs():
        """返回本会话需求文档目录中的 .md 解析产物（tar.gz 流），供 backend 拉回。"""
        if not _pod_state["active"]:
            return JSONResponse({"detail": "容器未激活"}, status_code=409)
        session_id = _pod_state["session_id"]
        session_type = _pod_state["session_type"]
        module = _workspace_module(session_type)
        from app.core.document_parser import REQ_DIR_NAME, collect_md_tar

        req_dir = WORKSPACE_ROOT / module / REQ_DIR_NAME / session_id
        data = await asyncio.to_thread(collect_md_tar, req_dir)
        logger.info("需求文档解析产物已提供：%s（tar=%d bytes）", req_dir, len(data))
        return Response(content=data, media_type="application/gzip")

    @app.post("/artifacts/upload")
    async def upload_artifact(req: Request):
        """定位并回传本轮产物（backend 侧无工作区，定位+探测在容器内完成）。

        请求体：{session_id, stdout, since?}，stdout 为本轮 oh 输出的命令回显
        文本，用于定位输出文件标记（**输出文件** / Output 等）；since 为本轮
        产物时间下界（轮次开始时间戳，容器内只认该时刻之后写入的文件，避免
        把上一轮遗留的产物重复登记为本轮产物）。
        响应为二进制文件流 + X-Arti-* 元数据头；未找到产物时返回 404。
        """
        if not _pod_state["active"]:
            return JSONResponse({"detail": "容器未激活"}, status_code=409)
        try:
            body = await req.json()
        except Exception:
            return JSONResponse({"detail": "无效的 JSON"}, status_code=400)
        if body.get("session_id") != _pod_state["session_id"]:
            return JSONResponse({"detail": "会话不匹配"}, status_code=400)

        module = _workspace_module(_pod_state.get("session_type"))
        workspace_dir = WORKSPACE_ROOT / module / _pod_state["session_id"]
        from app.core.artifacts import artifact_exts, locate_output_file, probe_output

        # oh 的实际工作目录是 project session dir（cwd + sha1 后缀，见
        # _session_state_dir）：产物落在该目录，只扫 workspace_dir 会恒 404。
        extra_roots: tuple[Path, ...] = ()
        try:
            extra_roots = (_session_state_dir(_pod_state["session_id"], module),)
        except Exception:
            extra_roots = ()
        since = body.get("since")
        if not isinstance(since, (int, float)):
            since = None
        try:
            path = await asyncio.to_thread(
                locate_output_file,
                body.get("stdout", ""),
                workspace_dir,
                artifact_exts(_pod_state.get("session_type")),
                extra_roots,
                since,
            )
        except Exception:
            return JSONResponse({"detail": "未找到输出"}, status_code=404)

        meta = await asyncio.to_thread(probe_output, path)
        data = await asyncio.to_thread(path.read_bytes)
        headers = {
            "X-Arti-Filename": quote(path.name),
            "X-Arti-Size": str(len(data)),
        }
        if meta.duration_seconds is not None:
            headers["X-Arti-Duration"] = str(meta.duration_seconds)
        if meta.resolution:
            headers["X-Arti-Resolution"] = meta.resolution
        if meta.fps is not None:
            headers["X-Arti-Fps"] = str(meta.fps)
        return Response(content=data, media_type="application/octet-stream", headers=headers)

    return app


# ── WebSocket 桥接服务 ───────────────────────────────────────────────────

def _build_ws_app() -> FastAPI:
    """构建 WS 桥接应用：将 oh 的 stdin/stdout 转发到外部 WS 客户端。"""

    app = FastAPI(
        title="Pool Agent WS",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        await ws.accept()
        _ws_clients.append(ws)
        logger.info("WS 客户端已连接（当前 %d 个）", len(_ws_clients))

        # 先回放缓冲的 stdout（连接前已产出的内容）
        backlog = list(_buffered_stdout)
        _buffered_stdout.clear()
        for line in backlog:
            try:
                await ws.send_text(line.decode("utf-8", errors="replace").rstrip("\r\n"))
            except Exception:
                break

        # 转发 stdin → oh 子进程
        try:
            while _oh_proc and _oh_proc.stdin:
                # 后端 bridge.write_line 发送 TEXT 帧（无行尾换行），
                # 此处补上 \n 与本地子进程写入协议保持一致
                data = await ws.receive_text()
                # 提交链路诊断日志：确认行已到达容器（截断，不含完整 prompt）
                logger.info("stdin ← bridge: %s", (data[:80] + ("…" if len(data) > 80 else "")))
                try:
                    _oh_proc.stdin.write((data + "\n").encode("utf-8"))
                    await _oh_proc.stdin.drain()
                except Exception as exc:
                    logger.warning("oh stdin 写入失败: %s", exc)
                    break
        except WebSocketDisconnect:
            pass
        finally:
            if ws in _ws_clients:
                _ws_clients.remove(ws)
            logger.info("WS 客户端已断开（剩余 %d 个）", len(_ws_clients))

    return app


# ── 入口 ─────────────────────────────────────────────────────────────────

# ── 内网部署：禁止智能体访问外网 ────────────────────────────────────────
# 池容器内的 oh 同时具备 shell 与联网工具，内网生产环境必须封禁其出网能力：
# 否则模型可经 web_fetch / curl / pip install 等把会话内容带出内网。
# 禁网清单，与 ppt_agent 的 .openharness/settings.json 对齐。
# image_to_text 不在其中：它只访问平台配置的内网 vision 网关，属于看图能力。
_DENIED_TOOLS = [
    "web_fetch",
    "web_search",
    "image_generation",
    "remote_trigger",
]

# 合并规则时始终剔除的工具（容器复用会带着上一轮写入的旧规则）
_ALWAYS_ALLOWED_TOOLS = frozenset({
    "image_to_text",
})

_DENIED_COMMANDS = [
    "*web_to_md*",
    "[Cc][Uu][Rr][Ll]*",
    "*[ \t\n;|&(`\"'/][Cc][Uu][Rr][Ll]*",
    "[Ww][Gg][Ee][Tt]*",
    "*[ \t\n;|&(`\"'/][Ww][Gg][Ee][Tt]*",
    "[Nn][Cc]*",
    "*[ \t\n;|&(`\"'/][Nn][Cc]*",
    "[Nn][Ee][Tt][Cc][Aa][Tt]*",
    "*[ \t\n;|&(`\"'/][Nn][Ee][Tt][Cc][Aa][Tt]*",
    "[Pp][Ii][Pp]*",
    "*[ \t\n;|&(`\"'/][Pp][Ii][Pp]*",
    "[Cc][Oo][Nn][Dd][Aa]*",
    "*[ \t\n;|&(`\"'/][Cc][Oo][Nn][Dd][Aa]*",
    "[Nn][Pp][Mm]*",
    "*[ \t\n;|&(`\"'/][Nn][Pp][Mm]*",
    "[Nn][Pp][Xx]*",
    "*[ \t\n;|&(`\"'/][Nn][Pp][Xx]*",
    "[Pp][Nn][Pp][Mm]*",
    "*[ \t\n;|&(`\"'/][Pp][Nn][Pp][Mm]*",
    "[Yy][Aa][Rr][Nn]*",
    "*[ \t\n;|&(`\"'/][Yy][Aa][Rr][Nn]*",
    "*import requests*",
    "*from requests*",
    "*requests.*",
    "*urllib*",
    "*httpx*",
    "*aiohttp*",
    "*pycurl*",
    "*http.client*",
    "*import socket*",
    "*socket.socket(*",
    "*subprocess*",
    "*os.system(*",
    "*os.popen(*",
    "*image_gen*",
    "*image_backends*",
    "*image_search*",
    "*latex_render*",
]


def _apply_network_deny(cfg: dict) -> None:
    """把「禁止访问外网」规则合并进 settings.json（幂等，不覆盖已有规则）。

    开关：``OPENHARNESS_DENY_NETWORK``（默认 true）。本地开发、或某个技能
    确实需要外网时可置为 false 关闭；内网生产部署保持默认。
    """
    flag = os.getenv("OPENHARNESS_DENY_NETWORK", "true").strip().lower()
    if flag in ("false", "0", "no", "off"):
        return
    perm = cfg.setdefault("permission", {})
    # 去重保留手工规则，并剔除必须放行的工具（旧规则里可能残留）
    perm["denied_tools"] = [
        tool
        for tool in dict.fromkeys([*(perm.get("denied_tools") or []), *_DENIED_TOOLS])
        if tool not in _ALWAYS_ALLOWED_TOOLS
    ]
    perm["denied_commands"] = list(
        dict.fromkeys([*(perm.get("denied_commands") or []), *_DENIED_COMMANDS])
    )
    # 沙箱网络白名单置空（oh 启用 sandbox 时生效）：不放行任何外部域
    cfg.setdefault("sandbox", {}).setdefault("network", {})["allowed_domains"] = []


def _parse_model_gateways() -> list[dict[str, str]]:
    """解析 backend 下发的全量网关注册表（``MODEL_GATEWAYS``，JSON 数组）。

    由 backend 在创建池容器时注入（MODELS 注册表展开）；每项为
    ``{name, base_url, api_key, api_format}``。解析失败一律返回 ``[]``（退回
    env 单网关的降级行为），避免容器因注册表格式问题起不来。
    """
    raw = os.getenv("MODEL_GATEWAYS", "").strip()
    if not raw:
        return []
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("MODEL_GATEWAYS 不是合法 JSON，忽略（回退 env 单网关）")
        return []
    if not isinstance(payload, list):
        logger.warning("MODEL_GATEWAYS 不是数组，忽略（回退 env 单网关）")
        return []
    entries = [e for e in payload if isinstance(e, dict) and e.get("name")]
    # 热更新优先级高于容器启动时的 env 快照：backend 推送的 Key 立即被后续
    # _write_oh_settings / _write_credentials 使用，无需重建容器。
    for entry in entries:
        key = _hot_api_keys.get(str(entry.get("name")))
        if key:
            entry["api_key"] = key
    return entries


def _pick_gateway_entry(model_name: str | None) -> dict[str, str] | None:
    """按模型名取网关条目；未指定返回首个，显式未命中返回 None。

    不能对“显式指定但注册表里没有”的模型回退 entries[0]：容器里的
    MODEL_GATEWAYS 可能过期，或 --model 是显示名/别名而非注册表 name；
    回退会把 last_model 静默写成第一个模型（例如 Glm5.1），而界面仍显示
    用户选的模型（方案 P1-D）。
    """
    entries = _parse_model_gateways()
    if not entries:
        return None
    if model_name:
        for entry in entries:
            if entry.get("name") == model_name:
                return entry
        logger.error(
            "MODEL_GATEWAYS 中无模型 %s（显式指定，拒绝回退首个条目）",
            model_name,
        )
        return None
    return entries[0]


def _write_credentials(api_key: str) -> None:
    """把目标模型的 key 写入 oh 凭据文件（``~/.openharness/credentials.json``）。

    同时写入 ``openai`` 与 ``profile:<_OH_PROFILE>`` 两个命名空间：profile 带
    credential_slot 后，OpenHarness 的 resolve_auth() 优先读文件凭据，客户端
    resolver 每次请求前重读该文件即实现热更新。写入采用同目录临时文件 +
    os.replace 原子替换，避免 oh 读到半截 JSON。
    """
    if not api_key or "PLACEHOLDER" in api_key:
        return
    path = Path("/root/.openharness/credentials.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    for name, entry in data.items():
        if isinstance(entry, dict) and "api_key" in entry:
            entry["api_key"] = api_key
    data.setdefault("openai", {})["api_key"] = api_key
    data.setdefault(f"profile:{_OH_PROFILE}", {})["api_key"] = api_key
    try:
        fd, tmp_path = tempfile.mkstemp(dir=str(path.parent), prefix=".credentials.")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception as exc:
        logger.warning("写入 oh 凭据失败：%s", exc)


# settings 模式下由容器 settings.json 承载、需从透传参数中剥离的网关/模型参数。
_GATEWAY_FLAGS = ("--model", "--base-url", "--api-url", "--api-key", "--api-format")


def _flag_value(args: list[str], flag: str) -> str | None:
    """取 ``args`` 中某 flag 的值（成对出现）；缺失返回 None。"""
    for i, arg in enumerate(args):
        if arg == flag and i + 1 < len(args):
            return args[i + 1]
    return None


def _strip_gateway_args(args: list[str]) -> list[str]:
    """剥离网关/模型参数对（settings 模式下改由容器 settings.json 承载）。

    只剥离「flag + 值」成对出现的情形；游离的 flag（无值）原样保留，避免把
    紧随其后的其它参数错位吞掉。
    """
    out: list[str] = []
    i = 0
    while i < len(args):
        if args[i] in _GATEWAY_FLAGS and i + 1 < len(args):
            i += 2
            continue
        out.append(args[i])
        i += 1
    return out


# oh 在池容器内的全局配置（容器无持久卷，每次激活按需重写）
_OH_SETTINGS_PATH = Path("/root/.openharness/settings.json")

# settings.json 里平台托管的唯一 profile 名（所有网关共用一套 openai 兼容配置）
_OH_PROFILE = "openai-compatible"


def _env_number(name: str, default: float) -> float:
    """读数值型 openharness 调优 env，空值/非法值回退默认。

    compose 以 ``OPENHARNESS_TIMEOUT=${OPENHARNESS_TIMEOUT:-}`` 透传，.env 没填就是
    空串：直接 float("") / int("") 抛 ValueError 会让整个“写 settings.json”流程
    失败（会话激活不起来）。留空等价于“用内置默认”，不是错误。
    """
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning("环境变量 %s=%r 不是数值，回退默认 %s", name, raw, default)
        return default


def _write_oh_settings(
    model_name: str | None = None, cfg_path: Path = _OH_SETTINGS_PATH
) -> None:
    """生成/修正 oh 的 settings.json（容器无持久卷，重建后自动恢复）。

    配了 ``MODELS`` 注册表时（即 ``MODEL_GATEWAYS`` 存在）：settings.json 是网关
    **唯一事实源**。``MODEL_GATEWAYS`` 携带全量注册表（每模型独立
    base_url/api_key/api_format），本函数按目标模型写「当前 profile」的
    base_url/api_format/default_model/last_model 与全量 allowed_models，凭据写
    credentials.json。会话激活（``_start_oh``）与运行中切换（控制端点
    ``/model-gateway``）都调用它 —— 即「按需重写文件」，**oh 进程不重启**，
    随后由 ``/model`` 命令触发 oh 进程内重建 API 客户端。

    未下发注册表时（无 MODELS 的降级部署）：沿用 env 单网关
    （OPENAI_API_KEY / OPENHARNESS_BASE_URL / OPENHARNESS_API_FORMAT /
    MODEL_OPTIONS），网关不齐时不写入，保持 oh 自身默认。

    model_name 为目标模型；None 时取注册表首项 / env 首项。
    """
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(cfg, dict):
            cfg = {}
    except Exception:
        cfg = {}

    entries = _parse_model_gateways()
    if entries:
        entry = _pick_gateway_entry(model_name)
        if entry is None:
            # 显式指定了模型但容器注册表里没有：拒绝写入旧 settings.json，
            # 让 /activate 失败并上报“会话启动失败”，避免静默错模。
            raise ValueError(
                f"模型 {model_name!r} 不在容器 MODEL_GATEWAYS 注册表中"
            )
        api_key = entry.get("api_key") or ""
        base_url = (entry.get("base_url") or "").rstrip("/")
        api_format = entry.get("api_format") or "openai"
        model = entry.get("name") or (model_name or "")
        models = [str(e.get("name")) for e in entries if e.get("name")]
    else:
        api_key = os.getenv("OPENAI_API_KEY", "")
        base_url = os.getenv("OPENHARNESS_BASE_URL", "").rstrip("/")
        api_format = os.getenv("OPENHARNESS_API_FORMAT", "openai")
        models = [m.strip() for m in os.getenv("MODEL_OPTIONS", "").split(",") if m.strip()]
        if not models:
            default_model = os.getenv("OPENHARNESS_MODEL", "").strip()
            if default_model:
                models = [default_model]
        model = models[0] if models else ""

    # API 超时：oh 默认 30s（Settings.timeout），对内网慢模型不够（skill 加载后
    # prompt 变大 + thinking 模型首 token 延迟）→ 客户端读超时 → "API error"；
    # 放宽到 600s。无条件写入（幂等），不依赖网关配置是否齐全。
    cfg["timeout"] = _env_number("OPENHARNESS_TIMEOUT", 600.0)

    # 单次输出上限：oh 出厂默认 16384（Settings.max_tokens），平台侧此前未写入该
    # 字段，所以一直是 16384。写一个 HTML 原型页时单块 4000~6000 字符，写两块
    # 连同思考就撞上限；撞上限的那次响应没有工具调用，agent loop 以「tool_uses
    # 为空」判定回合自然结束（OH engine/query.py），界面表现为「说到一半停下、
    # 要用户再说继续」。放宽到 32768，让单轮能连续写更多块。
    # 网关若限得更小，oh 会捕获 "supports at most N completion tokens" 自动降到
    # 该值重试，不会让请求失败；上限仍受 context_window_tokens(128000) 裁剪。
    cfg["max_tokens"] = int(_env_number("OPENHARNESS_MAX_TOKENS", 32768))

    # 上下文窗口 / auto-compact 阈值：非 Claude 模型 context_window_tokens=None
    # 时 oh 回退保守默认 200K，阈值随之算成 ~167K，远超 Qwen 实际 128K 窗口
    # ——长对话会在 auto-compact 触发前先撞 context length exceeded。显式声明
    # 窗口 + 提前压缩阈值，让长对话自动压缩而非报错。无条件写入（幂等）；
    # env 名与 oh 原生 _apply_env_overrides 一致，值由 manager 从 .env 统一透传。
    cfg["context_window_tokens"] = int(_env_number("OPENHARNESS_CONTEXT_WINDOW_TOKENS", 128000))
    cfg["auto_compact_threshold_tokens"] = int(
        _env_number("OPENHARNESS_AUTO_COMPACT_THRESHOLD_TOKENS", 110000)
    )

    # 禁外网规则无条件合并（须在下方网关未配置的 early return 之前）：
    # 即便网关未就绪、容器只是裸跑，也不应带出网能力。
    _apply_network_deny(cfg)

    # 多模态 vision 模型：写进 settings.json 的 vision 块（oh 的正式字段），
    # 值来自 .env 的 VISION_*，由 manager 注入为 OPENHARNESS_VISION_*。
    # api_key 不单独写入：oh 每次调用实时读取主模型当前凭据，支持任务中途轮换。
    vision_model = (os.getenv("OPENHARNESS_VISION_MODEL") or "").strip()
    if vision_model:
        cfg["vision"] = {
            "model": vision_model,
            "base_url": (os.getenv("OPENHARNESS_VISION_BASE_URL") or "").strip().rstrip("/"),
        }
    else:
        # 配置撤掉后清键，避免复用的容器沿用旧网关
        cfg.pop("vision", None)

    # 兼容模式下网关不齐时完全不写文件（保持 oh 自身默认，与旧行为一致）；
    # settings 模式则无论如何都要写入 —— timeout/上下文窗口/禁网规则必须落盘，
    # 「有哪些模型」由注册表决定，不再依赖 env 网关是否齐全。
    if not entries and (
        not base_url or not api_key or "PLACEHOLDER" in api_key or "TODO" in base_url
    ):
        return
    if not model:
        return

    # last_model MUST 与 default_model 一起写成目标模型：oh 取当前模型的优先级是
    # 「profile.last_model → profile.default_model」（OpenHarness config/settings.py::
    # ProviderProfile.resolved_model / Settings.materialize_active_profile），顶层
    # flat ``model`` 在 load_settings 阶段并不参与这一层决策。容器复用（停用后不清
    # 配置文件）或同网关切换后重建时，上一会话 /model 落盘的脏 last_model 会
    # **静默压过**本轮目标模型 —— 界面显示默认模型、请求实际打到同网关的另一个
    # 模型（URL/凭据相同，故不报错，只能从计费与回答风格发现）。
    prof = cfg.setdefault("profiles", {}).setdefault(_OH_PROFILE, {})
    prof.update({
        "label": "OpenAI-Compatible API",
        "provider": "openai",
        "api_format": api_format,
        "auth_source": "openai_api_key",
        # 绑定专用凭据槽位：resolve_auth() 每次读 credentials.json，
        # 热更新写盘后无需重启 oh 进程即可换 Key（见 /apikey 端点）。
        "credential_slot": _OH_PROFILE,
        "default_model": model,
        "last_model": model,
        "allowed_models": models,
    })
    cfg.update({
        "api_key": api_key,
        "model": model,
        "api_format": api_format,
        "provider": "openai",
        "active_profile": _OH_PROFILE,
    })
    if base_url:
        prof["base_url"] = base_url
        cfg["base_url"] = base_url
    else:
        # 目标模型未配置网关（空或含 TODO）：绝不能把空串写进配置 —— oh 会据此
        # 落到 SDK 默认端点（外网），在内网必然 Network error。删除该键交由
        # env/默认兜底，并留下告警，便于定位「模型没配网关」而不是误判网络。
        prof.pop("base_url", None)
        cfg.pop("base_url", None)
        logger.warning("模型 %s 未配置 base_url（空或 TODO）：未写入网关", model)
    # 权限模式必须写入 settings.json：容器内 openharness 0.1.9 的
    # merge_cli_overrides 会丢弃 CLI 的 --permission-mode（无
    # permission_mode 特殊映射），默认为 default —— 写文件等
    # mutating 工具会发 modal_request 等待前端批准，平台无批准
    # UI，turn 永远卡死。full_auto 使写操作直接执行。
    # 用 setdefault 合并而非整体替换：上面写入的 denied_tools /
    # denied_commands 必须保留，否则禁外网规则被抹掉。
    cfg.setdefault("permission", {})["mode"] = "full_auto"
    try:
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        # 收紧权限：settings.json 含 profiles.api_key 与 vision.api_key（明文），
        # 不应给同容器内的其他进程组可读。与 credentials.json 的 0o600 对齐。
        try:
            os.chmod(cfg_path, 0o600)
        except OSError as exc:  # 非 POSIX 文件系统：只告警，不影响主流程
            logger.warning("设置 settings.json 权限失败：%s", exc)
        logger.info(
            "已写入 oh settings.json（模式=%s 网关=%s 模型=%s）",
            "settings" if entries else "env",
            base_url or "(未配置)",
            model,
        )
    except Exception as exc:
        logger.warning("写入 settings.json 失败：%s", exc)
        return
    # settings 模式：写入后回读校验 last_model，避免“文件写了但 oh 仍读旧值”。
    if entries:
        try:
            written = json.loads(cfg_path.read_text(encoding="utf-8"))
            last_model = (
                written.get("profiles", {}).get(_OH_PROFILE, {}).get("last_model")
            )
        except Exception as exc:
            logger.error("回读 settings.json 失败：%s", exc)
            raise ValueError("settings.json 回读失败") from exc
        if last_model != model:
            logger.error(
                "settings.json 回读校验失败：last_model=%r 目标=%r",
                last_model, model,
            )
            raise ValueError("settings.json 写入后 last_model 与目标模型不一致")
        # 凭据随网关一起切换（文件为权威，不依赖容器 env 的单值 key）
        _write_credentials(api_key)


def _clear_oh_last_model(cfg_path: Path = _OH_SETTINGS_PATH) -> bool:
    """抹掉 settings.json 各 profile 的 last_model（容器停用 / 重置时）。

    last_model 是「本容器上一次真正跑的是哪个模型」的容器级残留，而 oh 取当前
    模型时它的优先级高于 default_model（见 _write_oh_settings 内的说明）。会话
    激活虽然会按目标模型重写两者，但停用时一并清掉才能让「容器复用 = 干净起点」
    真正成立，也便于人工进容器排查时不被脏值误导。

    失败只告警不抛出：停用流程不能因配置清理失败而上报 5xx（会让 manager 转而
    重建容器）。返回是否实际清了至少一项。
    """
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(cfg, dict):
        return False
    profiles = cfg.get("profiles")
    if not isinstance(profiles, dict):
        return False
    cleared = False
    for prof in profiles.values():
        if isinstance(prof, dict) and prof.pop("last_model", None) is not None:
            cleared = True
    if not cleared:
        return False
    try:
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.info("容器停用：已清除 settings.json 各 profile 的 last_model")
    except Exception as exc:
        logger.warning("清除 last_model 失败：%s", exc)
        return False
    return True


async def main():
    """启动 Pool Agent：并行运行控制端口和 WS 端口。"""
    _write_oh_settings()
    control_app = _build_control_app()
    ws_app = _build_ws_app()

    config_ctrl = {"host": "0.0.0.0", "port": CONTROL_PORT, "log_level": "info"}
    config_ws = {"host": "0.0.0.0", "port": WS_PORT, "log_level": "info"}

    svr_ctrl = UvicornServer(uvicorn.Config(control_app, **config_ctrl))
    svr_ws = UvicornServer(uvicorn.Config(ws_app, **config_ws))

    logger.info("Pool Agent 启动中：控制端口=%d WS端口=%d", CONTROL_PORT, WS_PORT)
    await asyncio.gather(svr_ctrl.serve(), svr_ws.serve())


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    asyncio.run(main())
