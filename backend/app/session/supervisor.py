"""会话生命周期编排器 —— 整个 oh 协议桥的核心。

职责
  - 管理所有活跃会话注册表（LiveSession 字典）
  - 驱动完整生命周期：创建 → LIVE ⇄ IDLE → COLD → (--resume) → LIVE
  - 单写入者串行 turn 执行 + 崩溃隔离 + turn 超时 + 空闲驱逐
  - 每轮对话产物注册（TurnArtifact）
  - 预暖池模式：会话结束归还容器（存档到 MinIO → 重置）

每个 LiveSession 封装 BackendRuntime + ProtocolAdapter + 状态簿记。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, AsyncGenerator
from urllib.parse import unquote

import aiohttp
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.models import (
    Conversation,
    ConversationTurn,
    SessionStatus,
    SessionStatusReason,
    SessionType,
    TurnArtifact,
    TurnStatus,
)
from app.plugins.registry import get_skill_config
from app.observability.metrics import SESSIONS_LIVE, track_turn
from app.core import credentials
from app.session import logs as log_stream
from app.core.adapter import ProtocolAdapter
from app.core.artifacts import ArtifactMeta, locate_output_file, probe_output_async
from app.session.lifecycle import IllegalTransition, SessionState, is_live_process, transition
from app.pool.admission import (  # noqa: F401
    CapacityFullError,
    ContainerPool,
    LoginQuotaExceeded,
    PoolAdmissionError,
)
from app.runtime.process import BackendProcessError, derive_session_id
from app.core.protocol import BackendEvent
from app.runtime.factory import BackendRuntime
from app.storage.s3 import storage_for_kind

# 预暖池延迟单例（非预暖池模式不引入 Docker 依赖）
async def _ensure_warm_pool():
    """复用 manager 全局单例（服务启动时已 initialize，避免重复创建容器）。"""
    from app.pool.manager import get_warm_pool

    return await get_warm_pool()

log = logging.getLogger(__name__)


# 工具调用护栏：注入系统提示词，约束模型不要发出空参数/必填字段缺失的
# 工具调用（openharness 0.1.9 对空 arguments 静默降级为 {}，会触发
# FileWriteTool 校验失败并拖长 turn）。经 --append-system-prompt 注入，
# 由 pool-agent 的 _resolve_system_prompt 合并进最终系统提示词。
_TOOL_CALL_GUARD = (
    "# 工具调用规范（tool-call-guard）\n"
    "调用任何工具（如 write_file、edit_file、run_command 等）时，"
    "必须提供完整、非空的参数：所有必填字段都要有有效值，"
    "绝不允许发出空参数（空对象 {}）或缺失必填字段的工具调用。"
    "如果信息不足，先向用户询问或说明需要补充的内容，"
    "不要生成无效的工具调用。\n"
)

# 需求文档解析提示：注入系统提示词，告知模型如用户消息中标注了需求文档
#（pdf / docx / pptx / html）的路径，应调用 read-document 技能解析（产物
# 输出到与源文件同目录、同名 .md），并以解析内容为需求依据。需求文档真实
# 保存在工作区之外的 module 级独立用户资料目录中，具体绝对路径由用户消息
# 标注；清空工作区重新设计时不得删除该目录中的文件。
_REQUIREMENT_DOC_HINT = (
    "# 需求文档解析（requirement-doc-hint）\n"
    "如果用户消息中标注了需求说明文档的路径（pdf / docx / pptx / html），处理方式：\n"
    "- pdf / docx / pptx：调用 read-document 技能解析为 markdown——"
    "以标注的源文件路径作为技能输入，解析产物输出到与源文件同目录、同名 .md；\n"
    "- html / htm：纯文本，无需转换，直接用 read_file 读取源文件内容；\n"
    "- 读取解析出的内容后，以其作为设计需求依据。\n"
    "需求文档保存在会话工作区之外的独立用户资料目录（module 级 requirement-docs/ 下），"
    "清空工作区重新设计不会影响它们；任何时候都不得删除该目录及其中的任何文件。\n"
)


def _merge_system_prompt(args: list[str], marker: str, section: str) -> list[str]:
    """幂等地把一段系统提示词合并进 --append-system-prompt 的值。

    click/typer 对重复的 --append-system-prompt 是后者覆盖前者，因此必须
    合并进已有参数值（技能提示词）之后，而不是新增第二个参数对——否则
    本地进程模式透传时技能提示词会被整段覆盖。含 marker 标记则跳过。
    """
    for i, a in enumerate(args):
        if (
            a == "--append-system-prompt"
            and i + 1 < len(args)
            and marker in args[i + 1]
        ):
            return args
    idx = next((i for i, a in enumerate(args) if a == "--append-system-prompt"), -1)
    if idx >= 0 and idx + 1 < len(args):
        args[idx + 1] = f"{args[idx + 1]}\n\n{section}"
    else:
        args += ["--append-system-prompt", section]
    return args


class SessionNotFound(KeyError):
    pass


class SessionBusy(Exception):
    """已有对话轮次在进行中（单写者约束）。"""


class TurnCapExceeded(Exception):
    pass


class BackendCrashed(Exception):
    """表示子进程在轮次中途退出（与错误分开处理）。"""


class LiveSession:
    """单个活跃 / 冷却会话的内存状态，封装 BackendRuntime + 状态簿记。"""

    def __init__(
        self,
        *,
        sid: uuid.UUID,
        login_name: str,
        cwd: Path,
        session_id: str,
        session_type: SessionType,
        permission_policy: str,
        extra_args: list[str],
        epoch: int,
    ) -> None:
        self.sid = sid
        self.login_name = login_name
        self.cwd = cwd
        self.session_id = session_id
        self.session_type = session_type
        self.permission_policy = permission_policy
        # 容器实际权限模式：池化容器启动时 settings.json 被写死 full_auto
        # （pool/agent.py _ensure_oh_settings）。会话策略（permission_policy）
        # 只是前端显示/DB 记录值，与容器实际模式可能不一致 —— 切换命令
        # 以本字段对比为准，否则会话策略一旦等于目标模式（default==default）
        # 就永不触发切换，容器一直 full_auto、审批弹窗永远不出现。
        self.container_permission_mode: str = "full_auto"
        self.extra_args = extra_args
        self.epoch = epoch
        self.state: SessionState = SessionState.CREATING

        # 后端运行时：OhBackendProcess 或 OhBackendContainer（WS-C、D3）。
        self.process: BackendRuntime | None = None
        self.adapter: ProtocolAdapter | None = None
        # 容器就绪标志：收到 oh 的 ready 事件后置 True。就绪前不向 oh
        # 写入任何内容（submit_line），避免产生空 prompt 的 phantom turn。
        self.ready: bool = False

        # 单写入者：同一时间最多一个对话轮次。
        self._busy = False
        self._turn_index: int = 0
        self._assistant_buf: list[str] = []
        self._turn_stdout: list[str] = []  # 无前缀的行，用于产物定位
        # 中断轮次保存点：本轮观察到的语义正确事件（平台侧快照，与 oh 内存
        # 消息解耦）。中断终态化时写入 ConversationTurn.recovered_context，
        # 供恢复会话时把上下文接回去（规避 oh 不落盘中断轮次导致的失忆）。
        self._turn_events: list[dict[str, Any]] = []
        # 中断上下文注入标记：恢复会话时（rehydrate / 新建 live）为 False，
        # 首轮提交前注入一次 recovered_context 后置 True，避免重复注入。
        self._recovery_injected: bool = False

        # 交互式审批：request_id → 等待客户端回复的 future。
        self._pending_approvals: dict[str, asyncio.Future[dict[str, Any]]] = {}
        # 待审批自动拒绝超时任务（F6）：保持引用防止中途被 GC
        self._approval_timeout_tasks: dict[str, asyncio.Task[None]] = {}

        # WS 连接跟踪（用于空闲驱逐）
        self.ws_connections: set[Any] = set()
        self.idle_since: float | None = None  # 进入 IDLE 的 monotonic 时间（无 WS）
        # 「页面仍打开但无真实交互」驱逐：last_activity 为最近一次真实活跃的
        # monotonic 时间（提交 / 审批 / turn 输出；WS 心跳不算），由
        # _no_activity_watch 巡检，超时驱逐（supervisor._evict_idle_ws）。
        self.last_activity: float = time.monotonic()
        self._no_activity_task: asyncio.Task[None] | None = None
        # 驱逐重入守卫（D3）：驱逐体第一个 await 前设置，try/finally 中清除
        self.evicting: bool = False
        self._idle_task: asyncio.Task[None] | None = None
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._log_task: asyncio.Task[None] | None = None

        # 预暖池：所属预暖容器池中的槽位索引。
        self.warm_pool_index: int | None = None

        # 中断后的上下文重置标记：中断可能让 oh 内存历史残留未闭合的
        # assistant tool_calls 消息（LLM 已返回 tool_calls 但工具结果因
        # 中断未回写）。直接复用该进程继续对话时，oh 会把不完整的消息
        # 历史发给 LLM API，触发 400 "An assistant message with 'tool_calls'
        # must be followed by tool messages..."。下次提交前据此重建进程
        # （--resume 恢复中断前最后完成轮次的干净快照），丢弃损坏上下文。
        self._interrupt_reset_pending: bool = False

    @property
    def busy(self) -> bool:
        return self._busy

    def is_live(self) -> bool:
        return self.process is not None and is_live_process(self.state)


class SessionSupervisor:
    """进程内注册表 + 生命周期驱动器。"""

    def __init__(self) -> None:
        self._sessions: dict[uuid.UUID, LiveSession] = {}
        # 租户配额检查 + 创建串行化锁（SS-3）：防止 TOCTOU 竞争
        self.quota_lock = asyncio.Lock()
        # 槽位池（WS-D）：唯一准入点，其 check-and-claim 在事件循环中原子执行
        self.pool = ContainerPool(
            evict_one=self._evict_longest_idle,
            evict_login_name_idle=self._evict_login_name_idle,
        )
        # 按 sid 的注册锁（SS-4）：COLD 重连时只有一个 WS 客户端触发恢复
        self._registration_locks: dict[uuid.UUID, asyncio.Lock] = {}
        # 按租户的驱逐锁（D4）：防止并发切换请求对同一会话双重驱逐
        self._login_name_evict_locks: dict[str, asyncio.Lock] = {}

    # --- 注册表查询 ----------------------------------------------------------

    def get(self, sid: uuid.UUID | str) -> LiveSession:
        sid = uuid.UUID(str(sid)) if not isinstance(sid, uuid.UUID) else sid
        if sid not in self._sessions:
            raise SessionNotFound(sid)
        return self._sessions[sid]

    def has(self, sid: uuid.UUID | str) -> bool:
        try:
            uuid.UUID(str(sid)) if not isinstance(sid, uuid.UUID) else sid
        except (ValueError, AttributeError):
            return False
        key = uuid.UUID(str(sid)) if not isinstance(sid, uuid.UUID) else sid
        return key in self._sessions

    def live_count(self) -> int:
        return sum(1 for s in self._sessions.values() if s.is_live())

    def list_live(self) -> dict[uuid.UUID, LiveSession]:
        """返回所有存活会话的副本快照。"""
        return dict(self._sessions)

    def count_live_for_login_name(self, login_name: str) -> int:
        """统计该登录名的活跃会话数（公开 API，SS-10 封装）。"""
        return sum(
            1
            for s in self._sessions.values()
            if s.login_name == login_name and s.is_live()
        )

    async def register_live_session(
        self, live: LiveSession, *, db: AsyncSession
    ) -> LiveSession:
        """在 per-sid 锁下登记（若为 COLD 则重注水）一个会话。

        单写者保证（SS-4）：当两个 WS 客户端并发重连到同一个 COLD 会话时，
        仅第一个触发 ``--resume``；第二个在锁上等待并复用已活跃的会话。
        """
        lock = self._registration_locks.setdefault(live.sid, asyncio.Lock())
        async with lock:
            existing = self._sessions.get(live.sid)
            if existing is not None and existing.is_live():
                return existing
            self._sessions[live.sid] = live
            try:
                if live.state == SessionState.COLD:
                    await self.rehydrate(live, db=db)
            except Exception as exc:
                # 启动失败 —— 删除占位符，让后续重试或另一客户端干净重连。
                if self._sessions.get(live.sid) is live:
                    self._sessions.pop(live.sid, None)
                # 后端启动失败（C3）/恢复失败（C4）收敛为 COLD 行供可重试；
                # 调用方的 `db` 可能已失效，因此使用全新会话。
                from app.runtime.process import BackendProcessError
                from app.session.recovery import RecoveryFailedError

                if isinstance(exc, (BackendProcessError, RecoveryFailedError)):
                    try:
                        from app import db as app_db

                        async with app_db.SessionLocal() as s:
                            await s.execute(
                                update(Conversation)
                                .where(Conversation.id == live.sid)
                                .values(status=SessionStatus.COLD)
                            )
                            await s.commit()
                    except Exception as db_exc:
                        log.warning(
                            "session %s: 收敛 COLD 失败: %s", live.sid, db_exc
                        )
                raise
            return live

    def remove_live_session(self, sid: uuid.UUID | str) -> None:
        """从注册表移除一个会话（公开 API，SS-10）。"""
        key = uuid.UUID(str(sid)) if not isinstance(sid, uuid.UUID) else sid
        self._sessions.pop(key, None)
        self._registration_locks.pop(key, None)

    @property
    def capacity(self) -> int:
        return settings.max_live_sessions

    # --- 创建会话 ------------------------------------------------------------

    async def create_session(
        self,
        *,
        db: AsyncSession,
        login_name: str,
        session_type: SessionType | None = None,
        permission_policy: str | None = None,
        extra_args: list[str] | None = None,
        user_name: str = "",
        extra_oh_args: list[str] | None = None,
    ) -> Conversation:
        """创建会话：DB 行 + 持久化工作空间 + 启动子进程。

        session_type 决定加载哪个设计技能，会话生命周期内不可变（一会话一技能）。
        session_id 在启动前从 cwd 推导（spec D8），确保 --resume 可用。
        login_name / user_name：GUIP 用户身份（内网环境真实值，dev 时为空）。
        """
        # 解析技能专属配置。
        st = session_type or SessionType.DESIGN_TASTE_FRONTEND
        skill_cfg = get_skill_config(st)
        if permission_policy is None:
            permission_policy = skill_cfg.default_permission_policy
        # 合并 skill 的 extra args 与用户提供的 args（用户 args 在后，优先级更高）。
        # extra_oh_args 是前端模型切换通道①发出的实际字段名（--model <name> 等）。
        merged_extra_args = list(skill_cfg.extra_args) + (extra_args or []) + (extra_oh_args or [])
        # 自建 / OpenAI 兼容网关接入：若用户指定了 --model 且网关已配置（非占位），
        # 则自动注入网关的 --base-url / --api-format / --api-key（模型名由网关按
        # --model 路由，三者共用同一网关与密钥）。幂等：仅当尚未显式指定时追加。
        merged_extra_args = self._apply_model_gateway(merged_extra_args)
        # 系统提示词增强：注入 --append-system-prompt，幂等合并（含标记跳过）。
        # ① 工具调用护栏：约束模型不要发出空参数的工具调用
        #（openharness 0.1.9 对空 arguments 静默降级为 {}，会触发
        # FileWriteTool 校验失败并拖长 turn）。
        # ② 需求文档解析提示：用户消息中标注需求文档路径时调用
        # read-document 技能解析上传文档（池容器恒携带该技能）。
        merged_extra_args = _merge_system_prompt(
            merged_extra_args, "tool-call-guard", _TOOL_CALL_GUARD
        )
        merged_extra_args = _merge_system_prompt(
            merged_extra_args, "requirement-doc-hint", _REQUIREMENT_DOC_HINT
        )
        sid = uuid.uuid4()
        # 工作区按技能模块分层（模块隔离）：{workspace_root}/{module}/{uuid}
        cwd = Path(settings.workspace_root) / skill_cfg.workspace_base_name / str(sid)
        # 在获取槽位之前（规范 D8）推导原生快照 id，使其在 spawn 时
        # 对后端环境变量（OH_SESSION_ID）可用 ——
        # 桩代码模拟 OpenHarness 的对话后快照写入，需要此值。
        session_id = derive_session_id(cwd)
        row_committed = False
        # 准入优先（WS-D）：配额 / 容量 / 驱逐 / 排队在任何副作用之前解析
        # 429/503 拒绝不留下 DB 行、工作空间或分阶段数据
        proc = await self.pool.acquire(
            login_name,
            sid,
            cwd=cwd,
            permission_mode=permission_policy,
            # 统一传递 derive 快照 id（H4）：warm_pool 容器内 OH_SESSION_ID /
            # MinIO 存档 key 均以此为准，与 rehydrate 路径（live.session_id）
            # 一致，避免同一会话两套存档前缀。process/container 模式非
            # resume 时不携带——build_command 依据 session_id 非 None 注入
            # --resume，全新会话会因 "Session not found" 启动失败。
            session_id=session_id if settings.session_runtime == "warm_pool" else None,
            # merged_extra_args 含 --model 及网关注入的 --base-url/--api-key/
            # --api-format，池子 oh 需要它们才能拿到凭据并路由模型
            extra_args=merged_extra_args or [],
            session_type=session_type.value if session_type else "unknown",
            env_overrides=self._backend_env(login_name, session_id),
        )
        try:
            cwd.mkdir(parents=True, exist_ok=True)
            expires_at = datetime.now(timezone.utc) + timedelta(seconds=settings.session_ttl_seconds)

            conv = Conversation(
                id=sid,
                login_name=login_name,
                session_id=session_id,
                workspace_path=str(cwd),
                session_type=st,
                status=SessionStatus.CREATING,
                permission_policy=permission_policy,
                extra_args=json.dumps(merged_extra_args or []),
                expires_at=expires_at,
                user_name=user_name,
            )
            db.add(conv)
            await db.commit()
            await db.refresh(conv)
            row_committed = True

            live = LiveSession(
                sid=sid,
                login_name=login_name,
                cwd=cwd,
                session_id=session_id,
                session_type=st,
                permission_policy=permission_policy,
                extra_args=merged_extra_args or [],
                epoch=0,
            )
            self._sessions[sid] = live

            await self._spawn(live, resume=False, backend=proc)
        except BaseException:
            # release 幂等：_spawn 已在自身失败时释放；
            # 此处覆盖 _spawn 之前的 stage-in/DB/registry 错误。
            await self.pool.release(sid)
            # 将失败的占位符从注册表中移除：创建失败后绝不能让
            # 会话以活跃状态可达。
            self._sessions.pop(sid, None)
            # CREATING 状态不得比创建尝试存活更久（规范
            # session-credential-gateway-hardening D6）：尽最大努力将
            # 已提交的行收敛为 COLD —— 记录日志，但绝不掩盖原始异常。
            # COLD 可恢复（重注水），不会彻底卡死。
            if row_committed:
                try:
                    await db.rollback()
                    await db.execute(
                        update(Conversation)
                        .where(Conversation.id == sid)
                        .values(status=SessionStatus.COLD)
                    )
                    await db.commit()
                except Exception as db_exc:  # noqa: BLE001 — best-effort only
                    log.warning(
                        "session %s: could not mark COLD after create failure: %s",
                        sid,
                        db_exc,
                    )
            raise
        # 将当前活跃状态回写到数据库行。
        conv.status = SessionStatus.LIVE
        await db.commit()
        await db.refresh(conv)
        return conv

    async def create_session_from_existing(
        self,
        conv: Conversation,
        login_name: str,
        *,
        db: AsyncSession,
    ) -> None:
        """为已存在的 DB 行重新武装（re-arm）一个 live 会话（重连到
        一个非 COLD、非活跃、其进程在网关重启时丢失的会话）。

        单写者保证（SS-4）：与 ``register_live_session`` 共用 per-sid 锁。
        两个 WS 客户端并发 resume 同一 COLD 会话时，仅第一个触发
        ``--resume`` spawn；第二个在锁上等待后直接复用已活跃的实例，
        不会产生第二个 oh 进程。
        """
        lock = self._registration_locks.setdefault(conv.id, asyncio.Lock())
        async with lock:
            existing = self._sessions.get(conv.id)
            if existing is not None and existing.is_live():
                # 另一客户端已完成 re-arm —— 复用其成果。
                return
            await self._create_session_from_existing_locked(
                conv, login_name, db=db
            )

    async def _create_session_from_existing_locked(
        self,
        conv: Conversation,
        login_name: str,
        *,
        db: AsyncSession,
    ) -> None:
        from pathlib import Path

        if conv.workspace_path:
            cwd = Path(conv.workspace_path)
        else:
            # 会话无 workspace_path 时按模块分层重建
            try:
                module = get_skill_config(conv.session_type).workspace_base_name
            except Exception:
                module = "workspace"
            cwd = Path(settings.workspace_root) / module / str(conv.id)
        cwd.mkdir(parents=True, exist_ok=True)
        session_id = conv.session_id or derive_session_id(cwd)
        extra_args = json.loads(conv.extra_args or "[]")
        # 恢复路径同样重放模型网关（幂等）：extra_args 可能缺失
        # --api-key/--base-url，重新注入保证 spawn 有凭据可用
        # （且容器内 settings.json 可能不存在）。
        extra_args = self._apply_model_gateway(extra_args)
        # 与 create_session 相同的「后端启动前 stage-in」保证（WS-B）。
        live = LiveSession(
            sid=conv.id,
            login_name=login_name,
            cwd=cwd,
            session_id=session_id,
            session_type=conv.session_type,
            permission_policy=conv.permission_policy,
            extra_args=extra_args,
            epoch=0,
        )
        live._turn_index = conv.turn_count
        # 恢复时清理残留 RUNNING 行（上次执行被中断、终态未落库）：标为 failed，
        # 避免前端历史永远显示“执行中”，也与后续新轮次索引保持一致。
        if conv.turn_count > 0:
            await db.execute(
                update(ConversationTurn)
                .where(
                    ConversationTurn.conversation_id == conv.id,
                    ConversationTurn.turn_index < conv.turn_count,
                    ConversationTurn.status == TurnStatus.RUNNING,
                )
                .values(
                    status=TurnStatus.FAILED,
                    error_message="interrupted by reconnection",
                    finished_at=datetime.now(timezone.utc),
                )
            )
            await db.commit()
        live.state = SessionState.CREATING
        self._sessions[conv.id] = live
        # Resume 语义（session-history-switch D10）：新的 live 进程必须恢复
        # 源会话的对话上下文。恢复决策走统一的 recovery 策略
        # （快照是否存在 + 已完成对话轮次数量）。一个会话若
        # 有已完成对话轮次但无快照时，此处抛出 RecoveryFailedError，
        # 不会静默以全新对话 spawn。
        import app.session.recovery as recovery
        from app.runtime.process import BackendProcessError

        try:
            decision = await recovery.resolve_for_conversation(
                conv.session_type,
                conversation_id=str(conv.id),
            )
            await self._spawn(
                live, resume=decision is recovery.ResumeDecision.RESUME
            )
        except (BackendProcessError, recovery.RecoveryFailedError, LoginQuotaExceeded):
            # 失败状态机（变更 2）：当活跃实例始终无法完成启动时
            # （C3 后端启动失败 / C4 恢复失败 / C5 并发配额超限），
            # 收敛为终态而非将行遗留在 CREATING/COLD —— 更不会留下悬空的
            # adapter=None 注册表条目。池槽位已在 _spawn 内部释放。
            live.state = SessionState.FAILED
            self._sessions.pop(conv.id, None)
            # 调用方的 `db` 可能在后端失败异常后处于失效事务状态，
            # 因此在一个全新会话上标记 COLD（可重试）。
            try:
                from app import db as app_db

                async with app_db.SessionLocal() as s:
                    await s.execute(
                        update(Conversation)
                        .where(Conversation.id == conv.id)
                        .values(status=SessionStatus.COLD)
                    )
                    await s.commit()
            except Exception as db_exc:
                log.warning(
                    "session %s: re-arm 失败后收敛 COLD 失败: %s", conv.id, db_exc
                )
            raise
        conv.status = SessionStatus.LIVE
        await db.commit()

    def _apply_model_gateway(self, args: list[str]) -> list[str]:
        """把 --model <name> 映射到模型网关（每模型独立 base_url/api_key）。

        MODELS 注册表为唯一配置源：按 --model 名精确匹配注册表条目，注入该
        模型专属的 base_url / api_key / api_format —— 不同模型可共用同一 URL，
        也可各自独立指向不同提供商。未匹配（模型不在注册表）时不注入网关
        参数，由 oh 回退容器级默认（settings.json 的 default_model）。
        由后端注入（不走前端白名单，避免泄露内部 URL / 密钥）。

        幂等：仅当 args 中尚不存在 --base-url / --api-key 时才追加，避免覆盖
        显式参数。条目 URL 为占位（TODO）或空时不注入。
        """
        if "--model" not in args:
            return args
        try:
            model_name = args[args.index("--model") + 1]
        except IndexError:
            return args
        entry = settings.get_model(model_name) if model_name else None
        if entry is None:
            return args
        base_url, api_key, api_format = entry.base_url, entry.api_key, entry.api_format
        if not base_url or "TODO" in base_url:
            return args  # 网关未配置：原样返回，由 oh 回退默认模型
        has_base = "--base-url" in args or "--api-url" in args
        has_key = "--api-key" in args
        out = list(args)
        if not has_base:
            out += ["--base-url", base_url]
        if not has_key and api_key and "PLACEHOLDER" not in api_key:
            out += ["--api-key", api_key]
        if "--api-format" not in out and api_format:
            out += ["--api-format", api_format]
        return out

    async def _spawn(
        self,
        live: LiveSession,
        *,
        resume: bool,
        backend: BackendRuntime | None = None,
    ) -> None:
        """Spawn（或重注水）``oh --backend-only`` 子进程。

        活跃槽位通过池（WS-D）获取 —— 既可由调用方（create 路径预获取
        ``backend``）获取，也可在此处（rehydrate / re-arm 路径）获取。
        在会话完全启动之前的任何失败都会释放该槽位，使排队的等待者
        能接管它。
        """
        # 新进程就绪前重置 ready：ready 事件已在 _await_ready 中消费，
        # 运行时就绪判定以本标志为准（避免事件泵永远等不到 ready 而挂死）。
        live.ready = False
        proc = backend
        if proc is None:
            # 恢复/重注水路径：会话 ID 统一使用 live.session_id（derive
            # 值）——warm_pool 模式下容器内 OH_SESSION_ID / MinIO 存档 key /
            # --resume 均以此为准（admission 优先取 backend_kwargs 的
            # session_id），与 create 路径保持一致，避免存档 key 错位。
            # process 模式仅在 resume 时携带 --resume（build_command 依据
            # session_id 非 None 注入），因此非 resume 不传。
            resume_session_id = live.session_id if (
                resume or settings.session_runtime == "warm_pool"
            ) else None
            # 运行时工厂（WS-C、D3）位于池之后：SESSION_RUNTIME
            # 选择 process（默认）或每会话一个一次性容器。
            # env_overrides 仅对进程运行时生效 —— 容器从挂载中派生环境。
            proc = await self.pool.acquire(
                live.login_name,
                live.sid,
                cwd=live.cwd,
                permission_mode=live.permission_policy,
                session_id=resume_session_id,
                extra_args=live.extra_args,
                session_type=live.session_type.value if live.session_type else "unknown",
                env_overrides=self._backend_env(live.login_name, live.session_id),
            )
        live.process = proc
        # 预暖池槽位索引提前登记到 live（而非挂在 process 上）：
        # teardown 会把 process 置 None，若索引只在 process 上，后续
        # _release_warm_pool_if_needed 将无法归还容器（池耗尽根因）。
        live.warm_pool_index = getattr(proc, "warm_pool_index", None)
        try:
            await proc.start()
            adapter = ProtocolAdapter(proc)
            await adapter.start()
        except BaseException:
            # 启动失败同样归还预暖池容器槽位（H1 归还链），否则容器
            # 永久 ACTIVE → 池耗尽（“无空闲容器可用”）。
            await self.pool.release(live.sid)
            await self._release_warm_pool_if_needed(live)
            raise

        await log_stream.log_event(
            str(live.sid), "info",
            f"[lifecycle] backend process started (runtime={settings.session_runtime})",
        )

        live.adapter = adapter
        live.state = transition(live.state, SessionState.WARM) if resume else SessionState.WARM
        SESSIONS_LIVE.inc()

        # 将诊断日志排入带界的 Redis 流。
        live._log_task = asyncio.create_task(self._drain_logs(live))
        # 消费启动事件（ready/state_snapshot/tasks_snapshot），防止它们
        # 泄露到首轮对话的事件流中。硬失败约定（规范 D5）：
        # 无 ready → FAILED + 完整清理，绝不进入 LIVE ——
        # 三条 spawn 路径（create/rehydrate/re-arm）共享此约定。
        try:
            await self._await_ready(live)
        except BaseException:
            live.state = SessionState.FAILED
            await log_stream.log_event(
                str(live.sid), "error",
                "[lifecycle] spawn failed — backend never became ready, session FAILED",
            )
            SESSIONS_LIVE.dec()
            await self._cancel_helpers(live)
            await proc.kill_group()  # idempotent; on EOF the process is gone
            await self.pool.release(live.sid)  # idempotent slot release (WS-D)
            # H1 归还链：ready 失败路径同样归还预暖池容器，否则槽位
            # 永久 ACTIVE → “无空闲容器可用（池大小=N）”。
            await self._release_warm_pool_if_needed(live)
            raise

    async def _await_ready(self, live: LiveSession, timeout: float = 15.0) -> None:
        """排空启动事件直到看到 ``ready``；否则硬失败。

        原生后端在启动时发出 ``ready`` + ``state_snapshot`` +
        ``tasks_snapshot``；若留在队列中，第一轮对话会将其作为帧重新发出。
        我们在此处消费它们，使第一轮对话只看到自身的事件。

        失败语义（规范 session-credential-gateway-hardening D5）：

        - ``ready`` 之前的 stdout EOF（后端退出，例如缺少 credential）
          -> 携带退出码的 :class:`BackendProcessError`；
        - 在 ``timeout`` 内未收到 ``ready`` -> 杀掉进程组，然后
          抛出 :class:`BackendProcessError`。
        """
        if live.adapter is None or live.process is None:
            raise RuntimeError(
                "session adapter/process not initialized before await_ready"
            )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        startup_types = {"ready", "state_snapshot", "tasks_snapshot", "compact_progress"}
        while True:
            remaining = max(0.1, deadline - loop.time())
            try:
                event = await asyncio.wait_for(live.adapter.events.get(), timeout=remaining)
            except asyncio.TimeoutError:
                log.warning("session %s: no ready event within timeout", live.sid)
                await log_stream.log_event(
                    str(live.sid), "error",
                    f"[lifecycle] backend produced no ready event within {timeout}s",
                )
                await live.process.kill_group()
                raise BackendProcessError(
                    "backend produced no ready event within startup timeout"
                )
            if event is None:
                # 进程在 ready 之前退出 —— 抛出退出码（覆盖因缺失
                # credential 而立即非零退出的情况）。
                code = await live.process.wait(timeout=1.0)
                recent = ""
                adapter = getattr(live, "adapter", None)
                recent_fn = getattr(adapter, "recent_log_text", None)
                if callable(recent_fn):
                    recent = recent_fn()
                detail = "" if not recent else f"; recent output:\n{recent}"
                await log_stream.log_event(
                    str(live.sid), "error",
                    f"[lifecycle] backend exited during startup (exit={code}){detail}",
                )
                raise BackendProcessError(
                    f"backend exited during startup (exit={code}){detail}"
                )
            if event.type == "ready":
                # 排出 ``ready`` 之后的启动事件爆发（state_snapshot、
                # tasks_snapshot…）。每个事件短暂带超时等待（非纯
                # 非阻塞排空），消除竞态：reader task 在高负载下尚未
                # 将爆发事件入队时，泄露的快照将以 stray "event" 帧
                # 的形式泄露到首轮对话中。
                # 在第一个非启动事件处停止，或在宽容超时后停止。
                while True:
                    try:
                        extra = await asyncio.wait_for(
                            live.adapter.events.get(), timeout=0.25
                        )
                    except asyncio.TimeoutError:
                        break
                    if extra is None:
                        break
                    if extra.type not in startup_types:
                        # 真正的对话轮次事件在启动排空中到达 ——
                        # 将其放回队列尾部而非丢弃。
                        await live.adapter.events.put(extra)
                        break
                # 启动排空完成即就绪：运行时（pump_ready / stream_turn 就绪泵）
                # 直接读标志（ready 事件已被本处消费）。
                live.ready = True
                await log_stream.log_event(
                    str(live.sid), "info", "[lifecycle] backend ready"
                )
                return
            # ready 之前的其他启动事件同样丢弃。

    def _backend_env(self, login_name: str, session_id: str | None = None) -> dict[str, str]:
        """WS-B：将后端的 config/data 树重定向到按登录名隔离的
        暂存目录，使用户级记忆保持连续且私有。provider credential 作为
        环境变量随行（节点级 credential 网关），每次 spawn 都重新解析 ——
        绝不经过用户文件，绝不缓存。

        ``SESSION_ID`` 对外暴露，使后端进程（包括忠实模拟 OpenHarness
        对话后快照写入的桩）能定位会话的快照目录。真实的 OpenHarness
        运行时（可选）尊重此变量作为稳定的快照标识，使快照以用于
        ``--resume`` 的同一 id 持久化（无损 RESUME）。
        参见 openspec 变更 2026-08-05-oh-session-id-resume-contract。"""
        env = {
            "OPENHARNESS_CONFIG_DIR": str(settings.local_data_root / login_name / "config"),
            "OPENHARNESS_DATA_DIR": str(settings.local_data_root / login_name / "data"),
            # Skills 根目录（镜像内 /skills）
            "OH_SKILLS_ROOT": settings.skills_root,
        }
        if session_id:
            env["SESSION_ID"] = session_id
            # OH_SESSION_ID：OpenHarness runtime.py 读取它作为稳定的快照
            # 会话 id（runtime.py），使快照以 --resume 使用的同一 derive id
            # 持久化（一对一绑定），避免随机 uuid 累积多个快照文件。
            env["OH_SESSION_ID"] = session_id
        cred = credentials.resolve_provider_credential()
        if cred is not None:
            env[cred[0]] = cred[1]
        # LLM 模型网关（OpenAI 兼容：DeepSeek/GLM，docker-compose 的 MODEL_* 或 MODELS）。
        # 映射为 oh 识别的标准环境变量，作为 --api-key/--base-url CLI 参数之外
        # 的后备通道——确保无 --model 请求时 oh 也能获得凭据并进入 ready。
        # 多网关模式（MODELS）下取注册表首个条目（默认模型）作为容器级后备网关；
        # 平台会话的逐模型精确路由仍由 _apply_model_gateway 按 --model 注入。
        default = settings.default_model_entry
        if default is not None:
            if default.api_key and "PLACEHOLDER" not in default.api_key:
                env["OPENAI_API_KEY"] = default.api_key
            if default.base_url and "TODO" not in default.base_url:
                env["OPENAI_BASE_URL"] = default.base_url
            if default.api_format:
                env["OPENHARNESS_API_FORMAT"] = default.api_format
            if default.name:
                env["OPENHARNESS_MODEL"] = default.name
        return env

    async def _evict_longest_idle(self) -> bool:
        """池驱逐钩子（WS-D，规范 4.4）：将最久空闲的空闲会话驱逐到
        COLD 并释放其槽位。当没有可驱逐对象时返回 False（池随后
        退回到其等待队列）。"""
        candidates = [
            s for s in self._sessions.values()
            if s.is_live() and not s.ws_connections and not s.busy and not s.evicting
        ]
        if not candidates:
            return False
        # 闲置最久者优先驱逐；从未进入闲置状态的会话排在最后。
        candidates.sort(key=lambda s: s.idle_since if s.idle_since is not None else float("inf"))
        # 如实上报真正的驱逐结果（D3）：重入跳过绝不能
        # 误导池去重试抢占一个从未释放的槽位。
        return await self._evict(candidates[0])

    async def _evict_login_name_idle(self, login_name: str) -> bool:
        """池登录名配额钩子（session-history-switch D2/D4）：将该登录名
        最久空闲、未挂接的会话降级到 COLD，使切换目标能接管释放的槽位。

        由 per-登录名驱逐锁串行化；候选会在锁下重新扫描，因为并发的
        切换可能已先行完成驱逐。内部驱逐错误会被记录并以 ``False``
        上报（D5.3），使 ``acquire`` 回退到现有的拒绝/排队路径。
        """
        lock = self._login_name_evict_locks.setdefault(login_name, asyncio.Lock())
        async with lock:
            candidates = [
                s for s in self._sessions.values()
                if s.login_name == login_name
                and s.is_live()
                and not s.ws_connections
                and not s.busy
                and not s.evicting
            ]
            if not candidates:
                return False
            candidates.sort(
                key=lambda s: s.idle_since if s.idle_since is not None else float("inf")
            )
            try:
                return await self._evict(candidates[0])
            except Exception:
                log.exception("login-name idle eviction failed (login_name=%s)", login_name)
                return False

    async def _persist_status(self, sid: uuid.UUID, status: SessionStatus) -> None:
        """尽力而为的 DB 状态镜像（驱逐/崩溃时为 COLD），使 REST 读取与
        跨重启的 WS 重注水分支能看到真实的生命周期状态。"""
        try:
            from app import db as _db

            async with _db.SessionLocal() as session:
                conv = await session.get(Conversation, sid)
                if conv is not None:
                    conv.status = status
                    await session.commit()
        except Exception:
            log.warning("status persist failed (sid=%s)", sid)

    async def _evict(self, live: LiveSession) -> bool:
        """优雅地将一个会话关闭到 COLD（快照保留）。

        当槽位真正被释放时返回 ``True``，在重入调用或不可驱逐状态
        时返回 ``False``（session-history-switch D3）。
        Failure semantics (D5): the ``evicting`` marker is always restored in
        ``finally``; the COLD transition + pool release run in a protected
        section so a teardown exception can never leak the slot (graceful
        shutdown failure already escalates to ``kill_group`` inside
        ``_teardown_process``); stage-out stays best-effort.
        """
        # 重入保护：在第一个 await 前检查和设置。
        if live.evicting:
            return False
        if live.state not in (SessionState.HOT, SessionState.WARM):
            return False
        live.evicting = True
        try:
            log.info("evicting session %s to COLD", live.sid)
            await log_stream.log_event(
                str(live.sid), "info",
                "[lifecycle] evicting to COLD (idle / capacity)",
            )
            try:
                await self._teardown_process(live, graceful=True)
            finally:
                # 保护区：一旦 teardown 执行完毕（即使中间抛出异常、
                # 进程被强制终止），槽位绝不可泄露 ——
                # COLD + release + 持久化无条件执行。
                try:
                    live.state = transition(live.state, SessionState.COLD)
                except IllegalTransition:
                    live.state = SessionState.COLD
                SESSIONS_LIVE.dec()
                # 释放的槽位唤醒池队列头部（WS-D）。
                await self.pool.release(live.sid)
                await self._release_warm_pool_if_needed(live)
                await self._persist_status(live.sid, SessionStatus.COLD)
            # 注：租户 stage-out 钩子已随 tenant 层移除（数据按 login_name
            # 落在本地数据根，无需回桶）。
            return True
        finally:
            live.evicting = False

    async def deactivate(self, sid: uuid.UUID | str) -> None:
        """停用（可恢复）：拆除进程并把会话降级为 COLD（快照/工作区保留）。

        由 POST /v1/sessions/{sid}/deactivate 调用。复用 ``_evict`` 语义：
        状态收敛为 COLD（可再次 activate 恢复），区别于 ``close`` 的
        CLOSED 终结态。已处于 COLD / 不可驱逐状态时为无操作。

        与 ``close`` 一致，停用后从注册表移除该会话：后续 WS resume /
        REST activate 均走 re-arm（create_session_from_existing）路径重建。
        """
        live = self.get(sid)
        await self._evict(live)
        self.remove_live_session(live.sid)

    async def yield_for_login(self, login_name: str) -> int:
        """新建自动让位（tenant_max_concurrent=1）：停用该登录名全部空闲
        live 会话（快照存 MinIO、槽位释放、降级 COLD 可随时恢复）。

        新建会话被配额拒绝时由创建端点调用 —— 新建即表达切换意图，
        不应要求用户先手动关闭旧会话。跳过正在执行轮次的会话
        （不打断进行中的工作，留给 429 提示）。返回实际停用数量。
        """
        n = 0
        for sid, live in list(self._sessions.items()):
            if live.login_name != login_name or not live.is_live() or live.busy:
                continue
            try:
                await self.deactivate(sid)
                n += 1
                log.info("session %s: 已自动让位（新建会话触发）", sid)
            except Exception as exc:
                log.warning("yield_for_login: 会话 %s 让位失败: %s", sid, exc)
        return n

    async def rehydrate(self, live: LiveSession, *, db: AsyncSession) -> None:
        """通过 ``oh --resume <session_id>`` 重注水一个 COLD 会话。"""
        if live.state != SessionState.COLD:
            return
        # 后端恢复前从本地数据目录重建工作空间（WS-B；
        # 失败时向调用方抛出恢复错误 → 上游 503）。
        # 从权威计数恢复内存中的对话轮次游标。
        # 网关重启时，孤儿 LIVE 会话被降级为 COLD，在 WS 重连时再恢复；
        # 但 LiveSession.__init__ 将 ``_turn_index`` 重置为 0。
        # 若不从 ``conv.turn_count`` 恢复，首轮恢复的对话将复用索引 0，
        # 与已提交的对话轮次在 uq_turns_conv_idx 约束下冲突（IntegrityError）。
        # ``create_session_from_existing`` 在 re-arm 路径已做此处理；
        # rehydrate 必须镜像同样的逻辑。参见变更
        # 2026-08-05-rehydrate-turn-index-restore。
        conv_row = (
            await db.execute(
                select(Conversation).where(
                    Conversation.id == live.sid,
                    Conversation.login_name == live.login_name,
                )
            )
        ).scalar_one_or_none()
        if conv_row is not None:
            live._turn_index = conv_row.turn_count
        # 单一决策入口：快照存在性 + 已完成的对话轮次数。
        # 无快照 + 有已完成轮次 → RecoveryFailedError（不 spawn）。
        import app.session.recovery as recovery

        decision = await recovery.resolve_for_conversation(
            live.session_type,
            conversation_id=str(live.sid),
        )
        await self._spawn(
            live, resume=decision is recovery.ResumeDecision.RESUME
        )

    # --- turn 执行 -----------------------------------------------------------

    async def pump_ready(self, sid: uuid.UUID | str) -> AsyncGenerator[dict[str, Any], None]:
        """WS 连接握手就绪泵：把 oh 的 ready 事件转发为 session_ready 帧。

        替代旧的 ``stream_turn(sid, "")`` 空文本泵 —— 不持久化轮次，
        因此不会产生空 prompt 的 phantom turn（RUNNING 卡死根因）。
        容器尚未挂载（spawn 进行中）时直接返回，由首个用户消息的
        stream_turn 就绪泵兜底。
        """
        live = self.get(sid)
        if live.busy:
            yield {"type": "busy"}
            return
        if live.adapter is None:
            return
        if live.ready:
            yield {"type": "session_ready"}
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + settings.turn_timeout_seconds
        err = await self._pump_until_ready(live, deadline)
        if err is not None:
            yield {"type": "turn_error", "message": err}
            return
        yield {"type": "session_ready"}

    async def _pump_until_ready(self, live: LiveSession, deadline: float) -> str | None:
        """泵事件直到收到 oh 的 ready 事件（容器就绪），不持久化任何轮次。

        返回 None 表示就绪；返回字符串为失败原因（超时 / 崩溃 / 后端错误）。
        调用方负责在就绪前不向 oh 写入内容。
        """
        loop = asyncio.get_running_loop()
        while not live.ready:
            timeout = max(0.1, deadline - loop.time())
            try:
                event = await asyncio.wait_for(live.adapter.events.get(), timeout=timeout)
            except asyncio.TimeoutError:
                return "容器启动超时，请重试"
            if event is None:
                return "backend process exited unexpectedly"
            if event.type == "ready":
                live.ready = True
                return None
            if event.type == "error":
                return event.message or "后端启动失败"
            # ready 前的其他事件（delta/tool 等）不应出现；忽略并继续等待
        return None

    async def _handle_model_switch(
        self, live: LiveSession, text: str, *, db: AsyncSession
    ) -> AsyncGenerator[dict[str, Any], None]:
        """处理 ``/model <name>`` 模型切换命令（前端通道②）。

        不启动 agent 轮次：校验模型注册表 → 重组 extra_args（--model +
        网关参数按新模型重算）→ 持久化 DB → 热重建 oh 进程（--resume
        恢复会话）→ 回执帧。重建失败时模型配置已保存，下次会话激活生效。
        """
        name = text[len("/model"):].strip()
        if not name or any(ch.isspace() for ch in name):
            yield {"type": "system", "message": "/model 用法：/model <模型名>"}
            return
        if settings.get_model(name) is None:
            known = ", ".join(m.name for m in settings.effective_models) or "（注册表无可用模型）"
            yield {"type": "system", "message": f"未知模型：{name}。可用模型：{known}"}
            return
        if name == self._current_model(live):
            yield {"type": "system", "message": f"当前已是模型 {name}"}
            return
        # 重组 extra_args：剥掉 --model 与旧网关参数，替换后按新模型重算网关。
        args = list(live.extra_args or [])
        new_args: list[str] = []
        i = 0
        while i < len(args):
            if args[i] in ("--model", "--base-url", "--api-key", "--api-format"):
                i += 2
                continue
            new_args.append(args[i])
            i += 1
        new_args = self._apply_model_gateway([*new_args, "--model", name])
        live.extra_args = new_args
        # 持久化 DB（rehydrate / re-arm 重建时以 DB 为准）。
        try:
            conv = await db.get(Conversation, live.sid)
            if conv is not None:
                conv.extra_args = json.dumps(new_args)
                await db.commit()
        except Exception as exc:
            log.warning("model switch persist failed (sid=%s): %s", live.sid, exc)
        # 热重建 oh 进程：沿用 idle 驱逐的停用路径，随后 rehydrate 重注水
        # （--resume 恢复会话；live 对象复用，WS 连接与广播不受影响）。
        try:
            await self._teardown_process(live, graceful=False)
            try:
                live.state = transition(live.state, SessionState.COLD)
            except IllegalTransition:
                live.state = SessionState.COLD
            SESSIONS_LIVE.dec()
            await self.pool.release(live.sid)
            await self._release_warm_pool_if_needed(live)
            await self.rehydrate(live, db=db)
            await self._persist_status(live.sid, SessionStatus.LIVE)
            yield {"type": "system", "message": f"模型已切换为 {name}，会话已就绪"}
            yield {"type": "session_ready"}
        except Exception as exc:
            log.exception("model switch rebuild failed (sid=%s)", live.sid)
            yield {
                "type": "system",
                "message": f"模型已保存为 {name}，但进程重建失败（{exc}）。请刷新页面重连。",
            }

    @staticmethod
    def _current_model(live: LiveSession) -> str | None:
        """从 live.extra_args 提取当前 --model 取值。"""
        args = live.extra_args or []
        for i, arg in enumerate(args):
            if arg == "--model" and i + 1 < len(args):
                return args[i + 1]
        return None

    async def stream_turn(
        self,
        sid: uuid.UUID | str,
        text: str,
        *,
        db: AsyncSession,
        permission_mode: str | None = None,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """运行一轮对话：submit_line → 流式事件 → turn_complete。

        Enforces single-writer (yields a ``busy`` frame if already running) and
        the per-turn timeout (kills the process group on expiry). Finalization
        (persist turn + register artifacts) happens BEFORE the terminal
        ``turn_complete``/``turn_error`` frame is yielded, so a consumer that
        ``break``s after the terminal frame still gets a persisted turn.

        ``permission_mode``（非 None 且与本会话当前策略不同）时，在提交
        用户文本前静默下发 /permissions set（命令回显不暴露前端）。
        """
        live = self.get(sid)
        if live.busy:
            yield {"type": "busy"}
            return

        # ── /model <name> 模型切换命令（前端通道②）──
        # 不启动 agent 轮次：拦截后校验 / 持久化 / 热重建 oh 进程并回执，
        # 绝不把命令作为用户消息发给 agent。
        if text.startswith("/model"):
            async for frame in self._handle_model_switch(live, text, db=db):
                yield frame
            return

        # ── 中断后上下文重建 ──
        # 中断时 oh 内存历史可能残留未闭合的 assistant tool_calls 消息（LLM
        # 已返回 tool_calls，但工具结果因中断未回写）。若直接复用该进程继续
        # 对话，oh 会把不完整历史发给 LLM API → 400 "An assistant message with
        # 'tool_calls' must be followed by tool messages..."。此处重建进程
        # （--resume 恢复中断前最后一个完成轮次的干净快照），丢弃损坏上下文。
        # 重建成功则继续正常提交流程；失败则终结本轮并提示重连，避免带病提交。
        if live._interrupt_reset_pending:
            live._interrupt_reset_pending = False
            try:
                await self._teardown_process(live, graceful=False)
                try:
                    live.state = transition(live.state, SessionState.COLD)
                except IllegalTransition:
                    live.state = SessionState.COLD
                SESSIONS_LIVE.dec()
                await self.pool.release(live.sid)
                await self._release_warm_pool_if_needed(live)
                await self.rehydrate(live, db=db)
                await self._persist_status(live.sid, SessionStatus.LIVE)
                await log_stream.log_event(
                    str(live.sid), "info",
                    "[turn] rebuilt backend after interrupt (clean context)",
                )
            except Exception as exc:
                log.exception("interrupt context rebuild failed (sid=%s)", live.sid)
                yield {
                    "type": "turn_error",
                    "message": f"会话上下文重建失败（{exc}）。请刷新页面重连后重试。",
                }
                return

        if live._turn_index >= settings.max_turns_per_session:
            yield {"type": "turn_error", "message": "max_turns_per_session exceeded"}
            return

        live._busy = True
        live._assistant_buf.clear()
        live._turn_stdout.clear()
        live._turn_events.clear()
        # 本轮用户 prompt 作为保存点第一条记录（中断后恢复时据此接回上下文）。
        live._turn_events.append({"role": "user", "text": text})

        # ── turn_index 对齐 ──
        # 会话中断后重连复用 live（非 COLD 分支）时，内存 _turn_index 可能滞后于
        # 数据库 turn_count（上次轮次 RUNNING 残留、终态未推进）。滞后时先把
        # 残留 running 行终态化为 failed（避免历史永远卡在“执行中”），再以
        # 数据库 turn_count 为准推进 —— 否则重复索引违反 uq_turns_conv_idx
        # （“turn could not be persisted”）。
        turn_index = live._turn_index
        conv = await db.get(Conversation, live.sid)
        if conv is not None and conv.turn_count > turn_index:
            await db.execute(
                update(ConversationTurn)
                .where(
                    ConversationTurn.conversation_id == live.sid,
                    ConversationTurn.turn_index < conv.turn_count,
                    ConversationTurn.status == TurnStatus.RUNNING,
                )
                .values(
                    status=TurnStatus.FAILED,
                    error_message="interrupted by reconnection",
                    finished_at=datetime.now(timezone.utc),
                )
            )
            await db.commit()
            turn_index = conv.turn_count
            live._turn_index = turn_index

        # 将对话轮次行持久化为 RUNNING。加保护，使持久化失败
        # （如重复索引、SS 回归）绝不能将 ``_busy`` 卡死在 True
        # 且不发出终态帧。
        turn = ConversationTurn(
            conversation_id=live.sid,
            turn_index=turn_index,
            prompt=text,
            status=TurnStatus.RUNNING,
        )
        try:
            db.add(turn)
            if conv is None:
                conv = await db.get(Conversation, live.sid)
            if conv is not None:
                conv.turn_count = turn_index + 1
                conv.last_active_at = datetime.now(timezone.utc)
            await db.commit()
            await db.refresh(turn)
        except Exception as exc:
            log.warning("turn persist failed (sid=%s): %s", live.sid, exc)
            try:
                await db.rollback()
            except Exception:
                pass
            live._busy = False
            yield {"type": "turn_error", "message": "turn could not be persisted"}
            return

        loop = asyncio.get_running_loop()
        deadline = loop.time() + settings.turn_timeout_seconds
        try:
            with track_turn():
                if live.adapter is None:
                    raise SessionNotFound(sid)
                # 容器就绪泵：oh 未发 ready 前不 submit_line —— 否则会创建
                # 空 prompt 的 phantom turn（RUNNING 卡死）且 oh 不响应。
                # 等待期间把 ready 事件转发为 session_ready 帧，让前端结束
                # 「模型思考中」占位并进入 live 态（等待容器归入模型思考）。
                if not live.ready:
                    startup_err = await self._pump_until_ready(live, deadline)
                    if startup_err is not None:
                        if live.process:
                            await live.process.kill_group()
                        await log_stream.log_event(
                            str(live.sid), "error",
                            f"[turn] failed idx={turn_index}: startup error — {startup_err}",
                        )
                        await self._finalize_turn(
                            live, turn, db, TurnStatus.FAILED, startup_err
                        )
                        yield {"type": "turn_error", "message": startup_err}
                        return
                    yield {"type": "session_ready"}
                # 静默切换执行策略：先于用户文本下发内部命令并丢弃其回显，
                # 再提交用户消息（切换配置不暴露给前端）。
                # 对比基准是容器实际模式（container_permission_mode，初始
                # full_auto），而非会话策略 —— 否则会话创建时策略即为目标
                # 模式（default==default）会跳过切换，容器始终 full_auto，
                # mutating 工具不产生 modal_request，审批流程永不触发。
                # 未携带 permission_mode 的提交（如 REST 兜底）按会话策略同步。
                target_mode = permission_mode or live.permission_policy
                if target_mode is not None and target_mode != live.container_permission_mode:
                    await self._switch_permission_mode(
                        live, target_mode, deadline
                    )
                    live.container_permission_mode = target_mode
                    live.permission_policy = target_mode
                    try:
                        conv = await db.get(Conversation, live.sid)
                        if conv is not None:
                            conv.permission_policy = target_mode
                            await db.commit()
                    except Exception as exc:
                        log.warning(
                            "permission_policy persist failed (sid=%s): %s",
                            live.sid, exc,
                        )
                # ── 恢复时注入中断上下文（仅一次）──
                # 若该会话最近一轮是被中断的、且平台侧存有 recovered_context
                # 保存点，在用户真实提交之前先向 oh 下发一段「上下文续接」内部
                # 指令，使设计智能体接得上上一个任务。它只复述语义正确事件
                # （用户诉求 / assistant 文本 / 工具调用结果），不含未闭合的
                # tool_calls 原始消息，故不会触发 LLM API 400。该指令对用户
                # 不可见（前端按 context_recovered 展示提示条），仅当前轮生效一次。
                if not live._recovery_injected:
                    recovery_ctx = await self._load_recovery_context(live, db)
                    if recovery_ctx:
                        live._recovery_injected = True
                        await live.adapter.submit_line(recovery_ctx)
                        yield {"type": "context_recovered", "message": recovery_ctx}
                        await asyncio.sleep(0.3)  # 让 oh 先消化上下文指令
                await live.adapter.submit_line(text)
                log.info(
                    "turn submitted (sid=%s idx=%d chars=%d)",
                    live.sid, turn_index, len(text),
                )
                await log_stream.log_event(
                    str(live.sid), "info",
                    f"[turn] submitted idx={turn_index} chars={len(text)} "
                    f"prompt={_clip_text(text)}",
                )
                # 内联事件泵，确保在终态 yield 之前完成收尾。
                # oh 事件落盘：操作/消息摘要写入会话日志（与前端推送
                # 解耦），assistant_delta 高频流式累积合并避免刷屏。
                delta_buf: list[str] = []
                while True:
                    timeout = max(0.1, deadline - loop.time())
                    try:
                        event = await asyncio.wait_for(
                            live.adapter.events.get(), timeout=timeout
                        )
                    except asyncio.TimeoutError:
                        if delta_buf:
                            await log_stream.log_event(
                                str(live.sid), "info",
                                f"[oh-assistant] "
                                f"{_clip_text(''.join(delta_buf), _DELTA_LOG_CHARS)}",
                            )
                        if live.process:
                            await live.process.kill_group()
                        await log_stream.log_event(
                            str(live.sid), "error",
                            f"[turn] timed out idx={turn_index} after {settings.turn_timeout_seconds}s — process group killed",
                        )
                        await self._finalize_turn(live, turn, db, TurnStatus.TIMED_OUT, "turn timed out")
                        yield {"type": "turn_error", "message": "turn timed out"}
                        return
                    if event is None:
                        # stdout EOF —— 崩溃 → FAILED + COLD。
                        if delta_buf:
                            await log_stream.log_event(
                                str(live.sid), "info",
                                f"[oh-assistant] "
                                f"{_clip_text(''.join(delta_buf), _DELTA_LOG_CHARS)}",
                            )
                        # 先终态化、再收敛 COLD：崩溃前已写入工作区的文件仍应登记
                        # 产物并推送预览（H6）。_handle_crash 会释放池容器并清空
                        # live.process —— 容器 deactivate 后 /artifacts/upload
                        # 返回 409、slot 也取不到，因此注册必须在释放之前完成。
                        has_artifact = await self._finalize_turn(
                            live, turn, db, TurnStatus.FAILED,
                            "backend process exited unexpectedly",
                        )
                        await self._handle_crash(live)
                        await log_stream.log_event(
                            str(live.sid), "error",
                            f"[turn] failed idx={turn_index}: backend process exited unexpectedly",
                        )
                        yield {"type": "turn_error", "message": "backend process exited unexpectedly", "turn_index": turn_index, "has_artifact": has_artifact}
                        return
                    if event.type == "assistant_delta":
                        delta_buf.append(event.message or "")
                        if sum(len(s) for s in delta_buf) >= _DELTA_LOG_CHARS:
                            await log_stream.log_event(
                                str(live.sid), "info",
                                f"[oh-assistant] "
                                f"{_clip_text(''.join(delta_buf), _DELTA_LOG_CHARS)}",
                            )
                            delta_buf.clear()
                    elif event.type == "assistant_complete":
                        # assistant_complete 携带权威全文，与已打印的流式 delta
                        # 内容重复：delta_buf 有残留则补打印，否则不再经
                        # _event_log_line 输出（其 assistant_complete 分支返回
                        # None），避免同一段消息在日志中出现两次。
                        if delta_buf:
                            await log_stream.log_event(
                                str(live.sid), "info",
                                f"[oh-assistant] "
                                f"{_clip_text(''.join(delta_buf), _DELTA_LOG_CHARS)}",
                            )
                            delta_buf.clear()
                        elif event.message:
                            await log_stream.log_event(
                                str(live.sid), "info",
                                f"[oh-assistant] "
                                f"{_clip_text(event.message, _DELTA_LOG_CHARS)}",
                            )
                    else:
                        if delta_buf:
                            await log_stream.log_event(
                                str(live.sid), "info",
                                f"[oh-assistant] "
                                f"{_clip_text(''.join(delta_buf), _DELTA_LOG_CHARS)}",
                            )
                            delta_buf.clear()
                        summary = _event_log_line(event)
                        if summary:
                            await log_stream.log_event(
                                str(live.sid), "info", summary,
                            )
                        # 中断轮次保存点：把工具调用/结果这类"语义正确"事件
                        # 单独累积（与高频 assistant_delta 区分，避免刷屏）。
                        # 仅记录可被安全复述的内容，绝不记录半截 tool_calls
                        # 原始消息（那正是触发 LLM API 400 的元凶）。
                        if event.type == "tool_started":
                            live._turn_events.append(
                                {"role": "tool", "kind": "call", "tool": event.tool_name}
                            )
                        elif event.type == "tool_completed":
                            live._turn_events.append(
                                {
                                    "role": "tool",
                                    "kind": "result",
                                    "tool": event.tool_name,
                                    "is_error": bool(event.is_error),
                                }
                            )
                    if event.type == "modal_request" and event.modal:
                        # full_auto 无值守策略：自动批准，不向客户端发审批帧
                        # （前端 full_auto 不渲染审批框，后端若在此等待必
                        # 300s 超时被自动拒绝）。skill 启动等 modal 确认
                        # 不受容器 settings.json 的 permission.mode 控制
                        # 仍会触发 —— 此处兜底自动放行，避免轮次卡死。
                        if live.permission_policy == "full_auto":
                            await self._auto_approve_modal(live, event)
                        else:
                            await self._await_approval(live, event)
                    if event.type == "line_complete":
                        # 在 yield 终态帧之前完成收尾。
                        await log_stream.log_event(
                            str(live.sid), "info",
                            f"[turn] completed idx={turn_index}",
                        )
                        has_artifact = await self._finalize_turn(live, turn, db, TurnStatus.COMPLETED, None)
                        yield {"type": "turn_complete", "turn_index": turn_index, "has_artifact": has_artifact}
                        return
                    frame = self._map_event(live, event, turn_index)
                    if frame is not None:
                        yield frame
        except asyncio.CancelledError:
            await log_stream.log_event(
                str(live.sid), "warning",
                f"[turn] interrupted idx={turn_index}",
            )
            has_artifact = await self._finalize_turn(live, turn, db, TurnStatus.INTERRUPTED, None)
            yield {"type": "turn_complete", "turn_index": turn_index, "interrupted": True, "has_artifact": has_artifact}
            raise
        except ConnectionError as exc:
            # 桥接断开（write_line 失败即报错，不静默丢弃）：立即终结轮次并收敛 COLD，
            # 客户端重连走 re-arm 重建 —— 避免用户空等到 turn_timeout。
            log.warning("turn %s bridge broken: %s", live.sid, exc)
            await log_stream.log_event(
                str(live.sid), "error",
                f"[turn] failed idx={turn_index}: backend bridge broken — {exc}",
            )
            await self._finalize_turn(
                live, turn, db, TurnStatus.FAILED, f"backend bridge broken: {exc}"
            )
            await self._handle_crash(live)
            yield {
                "type": "turn_error",
                "message": "会话连接中断，已自动保存进度。请重新发送消息（将自动恢复会话）",
            }
        except Exception as exc:
            log.exception("turn failed: %s", exc)
            await log_stream.log_event(
                str(live.sid), "error",
                f"[turn] failed idx={turn_index}: {exc}",
            )
            await self._finalize_turn(live, turn, db, TurnStatus.FAILED, str(exc))
            yield {"type": "turn_error", "message": str(exc)}
        finally:
            live._busy = False
            # 轮次输出也算真实活跃：重置「无操作驱逐」计时（页面开着超时不操作
            # 也释放，见 _no_activity_watch）。有连接时重启计时，无连接时无意义。
            live.last_activity = time.monotonic()
            if live.ws_connections:
                self._start_no_activity_timer(live)
            # 轮次结束后若无 WS 连接，立即开始空闲倒计时：退出页面后的容器
            # 在宽限期（idle_grace_seconds）后自动驱逐释放（归还槽位，方便
            # 其他用户排队进入）；有连接（state 仍 HOT）则无需释放。
            if not live.ws_connections and live.state == SessionState.WARM:
                live.idle_since = time.monotonic()
                self._start_idle_timer(live)
            # 注：租户 stage-out 钩子已随 tenant 层移除（数据按 login_name
            # 落在本地数据根，无需回桶）。

    async def _switch_permission_mode(
        self,
        live: LiveSession,
        mode: str,
        deadline: float,
    ) -> None:
        """静默切换 oh 权限模式：/permissions set 并丢弃回显事件。

        oh 会把命令行回显为 transcript_item(role=user)、命令结果回显为
        transcript_item(role=system)；两者都直接丢弃，避免切换配置
        暴露到对话流。切换超时/失败只记录日志，不阻塞用户轮次。
        """
        if live.adapter is None:
            return
        try:
            await live.adapter.submit_line(f"/permissions set {mode}")
        except Exception as exc:
            log.warning("permission switch submit failed (sid=%s): %s", live.sid, exc)
            return
        loop = asyncio.get_running_loop()
        while True:
            timeout = max(0.1, deadline - loop.time())
            try:
                event = await asyncio.wait_for(
                    live.adapter.events.get(), timeout=timeout
                )
            except asyncio.TimeoutError:
                log.warning(
                    "permission switch timeout (sid=%s, mode=%s)", live.sid, mode,
                )
                return
            if event is None:
                return
            # 必须等待切换命令所在 turn 彻底结束（line_complete）再返回：
            # backend_host 对每次 handle_line（含 slash 命令）都会发
            # line_complete，若这里提前 return，残留的 line_complete 会被
            # 紧随其后的用户文本 turn 消费，turn 被错误地立即判定完成，
            # 用户文本的 agent 事件（delta/tool/modal_request）全部滞留，
            # 表现就是「切换生效但 turn 秒完成无输出、审批永不弹窗」。
            if event.type == "line_complete":
                return

    def _map_event(self, live: LiveSession, event, turn_index: int) -> dict[str, Any] | None:
        """将 BackendEvent 映射为 WS 帧字典（规范 D2 事件映射）。"""
        t = event.type
        if t == "assistant_delta":
            live._assistant_buf.append(event.message or "")
            return {"type": "delta", "text": event.message or "", "turn_index": turn_index}
        if t == "assistant_complete":
            # 取消 P0-1 兼容性封装：直接以 final delta 推送完整文本。
            # final 帧语义 = 权威全文覆写（前端 replace），与 protocol.py
            # 契约「complete 覆写增量、禁止拼接」一致。
            live._assistant_buf = [event.message or ""]
            return {
                "type": "delta",
                "text": event.message or "",
                "turn_index": turn_index,
                "final": True,
            }
        if t == "tool_started":
            return {"type": "tool_start", "tool_name": event.tool_name, "tool_input": event.tool_input, "turn_index": turn_index}
        if t == "tool_completed":
            return {"type": "tool_end", "tool_name": event.tool_name, "output": event.output, "is_error": event.is_error, "turn_index": turn_index}
        if t == "todo_update":
            return {"type": "todo", "todo_markdown": event.todo_markdown, "turn_index": turn_index}
        if t == "line_complete":
            return {"type": "turn_complete", "turn_index": turn_index}
        if t == "modal_request":
            modal = event.modal or {}
            return {
                "type": "approval_request",
                "request_id": modal.get("request_id"),
                "modal": modal,
                "turn_index": turn_index,
            }
        if t == "error":
            return {"type": "turn_error", "message": event.message, "turn_index": turn_index}
        if t == "approval_timeout":
            # _await_approval 超时时注入的合成事件（A4）：
            # 使用结构化代码，客户端无需依赖消息文本匹配。
            return {
                "type": "turn_error",
                "code": "approval_timeout",
                "message": event.message or "approval request timed out; treated as rejected",
                "turn_index": turn_index,
            }
        if t == "ready":
            return {"type": "session_ready"}
        # 未知事件：透明透传（规范健壮性要求）。
        return {"type": "event", "event": event.model_dump(exclude_none=True), "turn_index": turn_index}

    async def _auto_approve_modal(self, live: LiveSession, event: Any) -> None:
        """full_auto 无值守策略下自动批准 modal 请求（不等待用户）。

        前端 full_auto 不渲染审批框，若后端在此等待回复将 300s 超时被自动
        拒绝（approval request timed out; treated as rejected）。容器模式
        settings.json 已强制 oh full_auto，但 skill 启动等 modal 确认不受
        permission.mode 控制仍会触发 —— 此处兜底自动放行，避免轮次卡死。
        """
        modal = getattr(event, "modal", None) or {}
        rid = modal.get("request_id")
        if not rid or live.adapter is None:
            return
        try:
            if (modal.get("kind") or "") == "question":
                # 无人值守无法作答：以空答案关闭，避免轮次卡死。
                await live.adapter.respond_question(rid, "")
            else:
                await live.adapter.respond_permission(rid, True, None)
            await log_stream.log_event(
                str(live.sid), "info",
                f"[approval] full_auto auto-approve rid={rid}",
            )
        except Exception:
            log.warning("full_auto auto-approve failed (sid=%s rid=%s)", live.sid, rid)

    async def _await_approval(self, live: LiveSession, event) -> None:
        """登记一个待处理的审批；客户端通过 respond_approval 回复。"""
        modal = event.modal or {}
        rid = modal.get("request_id")
        if not rid:
            return
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        live._pending_approvals[rid] = fut
        # 审批超时后自动拒绝（规范：未答复 -> 拒绝）。
        async def _timeout():
            try:
                await asyncio.wait_for(asyncio.shield(fut), timeout=settings.approval_timeout_seconds)
            except asyncio.TimeoutError:
                if not fut.done():
                    fut.set_result({"allowed": False, "reply": "reject", "answer": ""})
                    live._pending_approvals.pop(rid, None)
                    try:
                        if live.adapter is not None:
                            # 转发拒绝响应，使子进程解除阻塞。
                            if (modal.get("kind") or "") == "question":
                                await live.adapter.respond_question(rid, "")
                            else:
                                await live.adapter.respond_permission(rid, False, "reject")
                            # 向客户端推送结构化的 turn_error 帧
                            #（A4：code=approval_timeout，在 _map_event 中映射）。
                            await live.adapter.events.put(
                                BackendEvent(
                                    type="approval_timeout",
                                    message="approval request timed out; treated as rejected",
                                )
                            )
                    except Exception:
                        log.warning("approval timeout forwarding failed (sid=%s)", live.sid)
            except asyncio.CancelledError:
                # 及时答复（respond_approval 已取消本任务），或会话已拆除 ——
                # 无需自动拒绝。
                pass
            finally:
                live._approval_timeout_tasks.pop(rid, None)
        live._approval_timeout_tasks[rid] = asyncio.create_task(_timeout())

    async def respond_approval(
        self, sid: uuid.UUID | str, request_id: str, *, allowed: bool, reply: str | None = None, answer: str | None = None
    ) -> None:
        live = self.get(sid)
        fut = live._pending_approvals.pop(request_id, None)
        # F6: answered in time -> cancel the pending auto-deny timeout task.
        timeout_task = live._approval_timeout_tasks.pop(request_id, None)
        if timeout_task is not None and not timeout_task.done():
            timeout_task.cancel()
        log.info(
            "respond_approval(sid=%s rid=%s allowed=%s fut=%s adapter=%s)",
            sid, request_id, allowed, fut is not None, live.adapter is not None,
        )
        # F7：未挂接后端时 adapter 可能为 None；
        # assert 在 python -O 下会被移除，因此显式检查。
        if live.adapter is None:
            raise SessionNotFound(sid)
        modal_kind = None
        if fut is not None and not fut.done():
            fut.set_result({"allowed": allowed, "reply": reply, "answer": answer})
        # 转发给子进程。
        if answer is not None:
            await live.adapter.respond_question(request_id, answer)
        else:
            await live.adapter.respond_permission(request_id, allowed, reply)

    async def interrupt(self, sid: uuid.UUID | str) -> None:
        """中断当前活跃的对话轮次（规范：interrupt 取消当前活跃的轮次）。"""
        live = self.get(sid)
        if live.adapter is None:
            raise SessionNotFound(sid)
        await live.adapter.interrupt()
        # 中断后 oh 内存上下文可能残留未闭合的 assistant tool_calls 消息，
        # 直接继续会触发 LLM API 400（详见 LiveSession._interrupt_reset_pending）。
        # 标记以便下次 stream_turn 提交前重建进程恢复干净快照。
        live._interrupt_reset_pending = True

    async def _release_warm_pool_if_needed(self, live: LiveSession) -> None:
        """若该会话使用了预暖池容器，将其释放回池中。

        将工作区保存到 MinIO、停止 oh、重置容器。可安全多次调用
        —— 预暖池会追踪槽位状态。槽位索引登记在 ``live.warm_pool_index``
        （spawn 时从 backend 拷贝），不依赖 ``live.process`` ——
        进程拆除（置 None）后仍能归还容器，避免池槽位泄漏。
        """
        warm_idx = live.warm_pool_index
        if warm_idx is None:
            return
        try:
            await self.pool.release_warm_pool(
                str(live.sid), warm_idx
            )  # type: ignore[attr-defined]
        except Exception as exc:
            log.warning("Failed to release warm pool slot %s: %s", warm_idx, exc)
        finally:
            # 无论成功与否都清除登记，避免重复归还（release_warm_pool
            # 内部 _free_slot 幂等，但容器侧 /deactivate 应只调用一次）。
            live.warm_pool_index = None

    async def _handle_crash(self, live: LiveSession) -> None:
        """意外的 stdout EOF：使当前轮次失败，并切换到 COLD。"""
        # 崩溃诊断：尽力读取退出码 + 记录本轮最后输出尾部，
        # 落盘会话日志并实时推送给前端（log 帧）。
        exit_code: int | None = None
        if live.process is not None:
            try:
                exit_code = await live.process.wait(timeout=1.0)
            except Exception:  # noqa: BLE001 — best-effort
                pass
        tail = "\n".join(live._turn_stdout[-20:]) or "(无输出)"
        await log_stream.log_event(
            str(live.sid), "error",
            f"[crash] backend exited unexpectedly (exit={exit_code}); 崩溃前最后输出:\n{tail}",
        )
        log.warning("session %s backend crashed -> COLD (exit=%s)", live.sid, exit_code)
        if live.state in (SessionState.HOT, SessionState.WARM):
            live.state = SessionState.FAILED
            try:
                live.state = transition(live.state, SessionState.COLD)
            except IllegalTransition:
                live.state = SessionState.COLD
            SESSIONS_LIVE.dec()
            # 释放的槽位唤醒池队列头部（WS-D）。
            await self.pool.release(live.sid)
            await self._release_warm_pool_if_needed(live)
            await self._persist_status(live.sid, SessionStatus.COLD)
        # 关闭 backend 桥接资源（warm pool 模式下为容器 WS + ClientSession）：
        # _cancel_helpers 只停 adapter 读取任务，不关闭 backend —— ClientSession
        # 泄漏到 GC 时才报警告 "Unclosed client session"。shutdown 幂等，
        # 进程/桥接已死时安全返回。
        if live.process is not None:
            try:
                await live.process.shutdown(grace=0)
            except Exception:  # noqa: BLE001 — best-effort
                pass
        await self._cancel_helpers(live)

    async def _finalize_turn(
        self,
        live: LiveSession,
        turn: ConversationTurn,
        db: AsyncSession,
        status: TurnStatus,
        error: str | None,
    ) -> bool:
        """持久化轮次行 + 登记产物（best-effort）。

        如此包装，使持久化失败绝不会阻止终态帧被投递给客户端 ——
        轮次记录是 best-effort。返回本轮是否登记了产物（A1：
        ``turn_complete`` 帧携带 ``has_artifact``）。
        """
        has_artifact = False
        # 每个终态轮次都会消耗其索引：轮次开始时提交的 RUNNING 行占用
        # ``turn_index``（uq_turns_conv_idx），因此 FAILED/
        # TIMED_OUT/INTERRUPTED 轮次也必须推进，否则下一次提交会
        # 违反唯一约束。这与 ``conv.turn_count``（轮次开始时自增）
        # 以及重启路径（``_turn_index = conv.turn_count``）保持一致。
        live._turn_index += 1
        try:
            turn.status = status
            turn.error_message = error
            turn.assistant_text = "".join(live._assistant_buf) or None
            turn.finished_at = datetime.now(timezone.utc)
            # 中断轮次保存点：把平台侧观察到的语义正确事件序列化进
            # recovered_context，供恢复会话时注入上下文（见 stream_turn）。
            # 仅在 INTERRUPTED 时写入；COMPLETED/FAILED 无需（上下文已由
            # oh --resume 或全新会话承载）。存储事件快照而非 oh 内存消息，
            # 规避未闭合 tool_calls 触发 LLM API 400。
            if status is TurnStatus.INTERRUPTED and live._turn_events:
                try:
                    turn.recovered_context = json.dumps(
                        live._turn_events, ensure_ascii=False
                    )
                except Exception as exc:
                    log.warning("recovered_context serialize failed: %s", exc)
            db.add(turn)
            if status in (TurnStatus.COMPLETED, TurnStatus.INTERRUPTED, TurnStatus.FAILED):
                # FAILED 也登记产物：崩溃可能发生在文件已写入之后（H6），
                # 此时产物仍应保存并推送预览。
                has_artifact = await self._register_artifacts(live, turn, db)
                # 按技能保留策略裁剪超额的旧轮次产物（页面设计 10 轮、视频 1 轮等）
                await self._prune_artifact_turns(live, db)
            await db.commit()
        except Exception as exc:
            log.warning("turn finalize failed (sid=%s): %s", live.sid, exc)
            try:
                await db.rollback()
            except Exception:
                pass
            return False
        return has_artifact

    async def _register_artifacts(
        self, live: LiveSession, turn: ConversationTurn, db: AsyncSession
    ) -> bool:
        """定位 + 探测 + 持久化本轮产生的产物（规范 3.5）。

        当登记了产物行时返回 True。
        """
        stdout_blob = "\n".join(live._turn_stdout)
        # warm_pool 模式下 oh 产物落在池容器命名卷，backend 侧工作区为空，
        # 需经容器控制 API 拉取产物字节（定位+探测在容器内完成）；
        # process/container 模式在本地工作区定位。
        slot = getattr(getattr(live, "process", None), "_slot", None)
        tmp_path: Path | None = None
        try:
            if slot is not None:
                meta, tmp_path, art_name = await self._pull_artifact_from_pod(
                    slot, live, stdout_blob
                )
                if tmp_path is None:
                    return False
                src = tmp_path
            else:
                try:
                    from app.core.artifacts import artifact_exts

                    src = locate_output_file(
                        stdout_blob, live.cwd, artifact_exts(live.session_type.value)
                    )
                except Exception:
                    return False
                art_name = src.name
                try:
                    meta = await probe_output_async(src)
                except Exception:
                    meta = None
            storage = storage_for_kind(settings.storage_kind)
            # 产物 key 按技能模块分层（模块隔离）：
            # {module}/{sid}/{turn_index}/{art_name}
            try:
                module = get_skill_config(live.session_type).workspace_base_name
            except Exception:
                module = "workspace"
            key = f"{module}/{live.sid}/{turn.turn_index}/{art_name}"
            try:
                storage.save(key, src)
            except Exception as exc:
                log.warning("artifact save failed: %s", exc)
                return False
        finally:
            # warm_pool 分支的临时文件由本方法负责清理
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass
        art = TurnArtifact(
            conversation_id=live.sid,
            turn_index=turn.turn_index,
            storage_kind=settings.storage_kind,
            storage_key=key,
            filename=art_name,
            file_size_bytes=meta.file_size_bytes if meta else None,
            duration_seconds=meta.duration_seconds if meta else None,
            resolution=meta.resolution if meta else None,
            fps=meta.fps if meta else None,
        )
        db.add(art)
        return True

    async def _prune_artifact_turns(self, live: LiveSession, db: AsyncSession) -> None:
        """按技能保留策略裁剪超额的旧轮次产物（TurnArtifact 行 + 存储对象）。

        ``SkillConfig.retain_artifact_turns`` 定义保留最近 N 轮产物；更早轮次的
        产物会被删除，使 MinIO 中的产物与前端轮次切换条保持一致。
        页面设计/流程图保留 10 轮，视频渲染仅保留当前轮（体积大）。
        与 ``_register_artifacts`` 同事务（commit 前调用，autoflush 可见本轮行）。
        """
        try:
            retain = get_skill_config(live.session_type).retain_artifact_turns
        except Exception:
            retain = 10
        if retain <= 0:
            return
        try:
            rows = (
                await db.execute(
                    select(TurnArtifact).where(TurnArtifact.conversation_id == live.sid)
                )
            ).scalars().all()
        except Exception:
            return
        if not rows:
            return
        latest = max(r.turn_index for r in rows)
        cutoff = latest - retain + 1
        stale = [r for r in rows if r.turn_index < cutoff]
        if not stale:
            return
        storage = storage_for_kind(settings.storage_kind)
        for art in stale:
            try:
                storage.delete(art.storage_key)
            except Exception:
                pass
            await db.delete(art)
        log.info(
            "会话 %s 按保留策略裁剪 %d 个旧轮次产物（retain=%d）",
            live.sid, len(stale), retain,
        )

    async def _pull_artifact_from_pod(
        self, slot: Any, live: LiveSession, stdout_blob: str
    ) -> tuple[ArtifactMeta | None, Path | None, str]:
        """从池容器控制 API 拉取本轮产物字节。

        返回 (meta, 临时文件路径, 原始文件名)；未找到/失败时返回 (None, None, "")。
        临时文件由调用方负责删除。
        """
        url = f"{slot.control_url}/artifacts/upload"
        # 会话 ID 必须与容器内 _pod_state 一致（H4）：容器激活时写入的是
        # derive 快照 id（live.session_id），而 live.sid 是原始 UUID ——
        # 传错会触发 /artifacts/upload 的 session mismatch 400，产物
        # 定位恒失败，has_artifact 恒 false（前端无预览）。
        payload = {
            "session_id": str(live.session_id or live.sid),
            "stdout": stdout_blob,
        }
        try:
            timeout = aiohttp.ClientTimeout(total=60)
            async with aiohttp.ClientSession(timeout=timeout) as sess:
                async with sess.post(url, json=payload) as resp:
                    if resp.status != 200:
                        body_tail = (await resp.text())[:200]
                        log.warning(
                            "pod 产物定位失败（%s → %s）: HTTP %s %s",
                            slot.container_name, url, resp.status, body_tail,
                        )
                        return None, None, ""
                    data = await resp.read()
                    headers = resp.headers
        except Exception as exc:
            log.warning("拉取池容器产物失败（%s）: %s", slot.container_name, exc)
            return None, None, ""
        if not data:
            return None, None, ""
        art_name = unquote(headers.get("X-Arti-Filename", "artifact.mp4"))
        meta = ArtifactMeta(file_size_bytes=len(data))
        try:
            meta.duration_seconds = float(headers["X-Arti-Duration"])
        except (KeyError, ValueError):
            pass
        meta.resolution = headers.get("X-Arti-Resolution")
        try:
            meta.fps = int(headers["X-Arti-Fps"])
        except (KeyError, ValueError):
            pass
        suffix = Path(art_name).suffix or ".mp4"
        fd, tmp = tempfile.mkstemp(prefix=f"{live.sid}-", suffix=suffix)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        except Exception:
            try:
                Path(tmp).unlink(missing_ok=True)
            except Exception:
                pass
            raise
        return meta, Path(tmp), art_name

    async def _drain_logs(self, live: LiveSession) -> None:
        """将非协议的 stdout 行转发到受限的 Redis 日志流。"""
        if live.adapter is None:
            return
        try:
            while True:
                line = await live.adapter.logs.get()
                if line is None:
                    return
                live._turn_stdout.append(line)
                # 非协议 stdout 落盘（后端调试）
                await log_stream.append_log(str(live.sid), line)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    # --- WS 连接 / 空闲跟踪 --------------------------------------------------

    def attach_ws(self, sid: uuid.UUID | str, ws: Any) -> LiveSession:
        live = self.get(sid)
        live.ws_connections.add(ws)
        self._cancel_idle_timer(live)
        live.idle_since = None  # has an active connection now
        if live.state == SessionState.WARM:
            live.state = transition(SessionState.WARM, SessionState.HOT)
        # 有连接即视为活跃：启动「无操作驱逐」计时（页面开着超时不操作也释放）
        live.last_activity = time.monotonic()
        self._start_no_activity_timer(live)
        return live

    def detach_ws(self, sid: uuid.UUID | str, ws: Any) -> None:
        try:
            live = self.get(sid)
        except SessionNotFound:
            return
        live.ws_connections.discard(ws)
        self._cancel_no_activity_timer(live)
        if not live.ws_connections and live.state == SessionState.HOT:
            live.state = transition(SessionState.HOT, SessionState.WARM)
            live.idle_since = time.monotonic()
            self._start_idle_timer(live)

    def _start_idle_timer(self, live: LiveSession) -> None:
        self._cancel_idle_timer(live)
        live._idle_task = asyncio.create_task(self._idle_evict(live))

    def _cancel_idle_timer(self, live: LiveSession) -> None:
        if live._idle_task is not None:
            live._idle_task.cancel()
            live._idle_task = None

    async def _idle_evict(self, live: LiveSession) -> None:
        try:
            await asyncio.sleep(settings.idle_grace_seconds)
            # 进行中的轮次不打断（与 yield_for_login 语义一致）：turn 结束后
            # stream_turn 会重新调度空闲计时，届时若无连接再驱逐。
            if (
                not live.ws_connections
                and live.state == SessionState.WARM
                and not live.busy
            ):
                await self._evict(live)
        except asyncio.CancelledError:
            pass

    # --- 「页面仍打开但无真实交互」驱逐 ---------------------------------------
    # 有人开着页面不离开但长时间不操作时，容器会被一直占用，阻塞其他用户排队。
    # 这里以「真实活跃」（提交 / 审批 / turn 输出）为锚点启动独立计时：超时后
    # 向各 WS 广播 session_evicted 通知帧（前端据此冻结自动 resume 重连，防止
    # 容器被立刻重新唤醒），关闭连接，再走 _evict 回收容器；用户下次提交时前端
    # unfreeze → resume=true → 后端 rehydrate（create_session_from_existing）
    # 按需唤醒。

    def touch_activity(self, sid: uuid.UUID | str) -> None:
        """标记一次真实活跃（提交 / 审批等），并重启「无操作驱逐」计时。

        WS 心跳、连接保持不算活跃——它们无法区分「用户在阅读」和「人已离开」。
        """
        try:
            live = self.get(sid)
        except SessionNotFound:
            return
        live.last_activity = time.monotonic()
        if live.ws_connections:
            self._start_no_activity_timer(live)

    def _start_no_activity_timer(self, live: LiveSession) -> None:
        self._cancel_no_activity_timer(live)
        live._no_activity_task = asyncio.create_task(self._no_activity_watch(live))

    def _cancel_no_activity_timer(self, live: LiveSession) -> None:
        if live._no_activity_task is not None:
            live._no_activity_task.cancel()
            live._no_activity_task = None

    async def _no_activity_watch(self, live: LiveSession) -> None:
        try:
            await asyncio.sleep(settings.no_activity_evict_seconds)
            if (
                live.ws_connections
                and not live.busy
                and not live.evicting
                and live.state in (SessionState.HOT, SessionState.WARM)
                and time.monotonic() - live.last_activity
                >= settings.no_activity_evict_seconds
            ):
                await self._evict_idle_ws(live)
        except asyncio.CancelledError:
            pass

    async def _evict_idle_ws(self, live: LiveSession) -> None:
        """驱逐「页面仍打开但长时间无操作」的会话（归还容器，其他用户可排队进入）。"""
        if live.evicting or live.state not in (SessionState.HOT, SessionState.WARM):
            return
        if not live.ws_connections or live.busy:
            return
        log.info(
            "session %s: 页面无操作超过 %ss，驱逐释放容器（其他用户可排队进入）",
            live.sid, settings.no_activity_evict_seconds,
        )
        await log_stream.log_event(
            str(live.sid), "info",
            "[lifecycle] evicting to COLD (no activity, ws still open)",
        )
        # 先通知所有存活连接：前端收到 session_evicted 后 freeze，停止自动
        # resume 重连（否则会立刻把容器重新唤醒，驱逐白做）。再关闭连接。
        for conn in list(live.ws_connections):
            try:
                await conn.send_json({"type": "session_evicted", "reason": "no_activity"})
            except Exception:
                pass
            try:
                await conn.close(code=4001, reason="no_activity_evicted")
            except Exception:
                pass
        # 关闭连接会触发 detach_ws（state HOT→WARM + 启动空闲计时）；随后的
        # _evict 对 HOT/WARM 皆可，且 evicting 守卫防重入——驱逐后 state 已
        # COLD，60s 空闲计时醒来检查 state==WARM 失败，不会重复驱逐。
        await self._evict(live)

    # --- 清理 / 关闭 ---------------------------------------------------------

    async def _teardown_process(self, live: LiveSession, *, graceful: bool) -> None:
        await log_stream.log_event(
            str(live.sid), "info",
            f"[lifecycle] teardown process graceful={graceful}",
        )
        if live.adapter is not None:
            try:
                if graceful:
                    await live.adapter.shutdown()
            except Exception:
                pass
        if live.process is not None:
            if graceful:
                try:
                    await live.process.shutdown(grace=10.0)
                except Exception:
                    await live.process.kill_group()
            else:
                await live.process.kill_group()
        await self._cancel_helpers(live)

    async def _cancel_helpers(self, live: LiveSession) -> None:
        for task_attr in ("_idle_task", "_no_activity_task", "_heartbeat_task", "_log_task"):
            task = getattr(live, task_attr, None)
            if task is not None:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
                setattr(live, task_attr, None)
        # F6：取消所有未完成的审批自动拒绝定时器，防止它们在
        # 会话拆除后仍挂起完整的 approval_timeout。
        for _rid, timeout_task in list(live._approval_timeout_tasks.items()):
            if not timeout_task.done():
                timeout_task.cancel()
        live._approval_timeout_tasks.clear()
        if live.adapter is not None:
            await live.adapter.stop()
            live.adapter = None
        live.process = None

    async def close(
        self,
        sid: uuid.UUID | str,
        *,
        db: AsyncSession,
    ) -> None:
        """DELETE：杀掉进程，清理工作区/快照/产物/redis，进入终结态。

        由 DELETE /v1/sessions/{sid} 调用（软删除）。保留已完成轮次的
        终态记录（规范：DELETE 保留已完成轮次的历史）。
        状态收敛为 CLOSED（终结态，不可再激活）；停用（可恢复）走
        ``deactivate``（COLD）。
        """
        live = self.get(sid)
        await self._teardown_process(live, graceful=False)
        if live.state in (SessionState.HOT, SessionState.WARM):
            SESSIONS_LIVE.dec()
        live.state = SessionState.COLD
        # 释放的槽位唤醒池队列头部（WS-D）；已是 COLD 时无操作。
        await self.pool.release(live.sid)
        # 注：租户 stage-out/destroy 钩子已随 tenant 层移除（数据按 login_name
        # 落在本地数据根，无需回桶）。
        # 预暖池：将容器释放回池中（保存会话到 MinIO + 重置）。
        await self._release_warm_pool_if_needed(live)
        # 步骤 d：到此才删除本地工作区（+ 原生快照目录；
        # 阻塞式 rmtree 卸载到线程池，SS-17）。
        if live.cwd.exists():
            await run_in_threadpool(shutil.rmtree, live.cwd, ignore_errors=True)
        # 删除 oh 原生快照目录（OPENHARNESS_DATA_DIR/sessions/{cwd.name}-{digest}），
        # 与工作区生命周期一致。此前 close 只删工作区 cwd（workspace_root 下），
        # 快照目录（local_data_root/{login}/data/sessions/...）逐会话残留：
        # 目录内的 json（latest.json / session-{id}.json）会被覆盖/更替，但
        # 项目子目录本身永不删除，导致目录持续堆积。
        # 仅删除当前会话对应的子目录，绝不动 data/sessions 根（各会话目录独立）。
        try:
            import hashlib

            snap_root = (
                Path(settings.local_data_root) / live.login_name / "data" / "sessions"
            )
            if snap_root.exists():
                resolved_cwd = Path(live.cwd).resolve()
                digest = hashlib.sha1(str(resolved_cwd).encode("utf-8")).hexdigest()[:12]
                snap_dir = snap_root / f"{resolved_cwd.name}-{digest}"
                if snap_dir.exists():
                    await run_in_threadpool(shutil.rmtree, snap_dir, ignore_errors=True)
        except Exception as exc:
            log.warning("清理 oh 快照目录失败: %s", exc)
        # 会话终结：关闭日志句柄（文件保留供排查）
        await log_stream.clear_logs(str(sid))
        # 删除产物文件（行通过 ondelete CASCADE 保留供审计，
        # 但规范要求清理资源；删除存储对象和产物行，保留对话轮次行）。
        arts = (await db.execute(
            select(TurnArtifact).where(TurnArtifact.conversation_id == live.sid)
        )).scalars().all()
        storage = storage_for_kind(settings.storage_kind)
        for art in arts:
            try:
                storage.delete(art.storage_key)
            except Exception:
                pass
            await db.delete(art)
        conv = await db.get(Conversation, live.sid)
        if conv is not None:
            conv.status = SessionStatus.CLOSED
            conv.workspace_path = None
        await db.commit()
        self.remove_live_session(live.sid)

    async def shutdown_all(self) -> None:
        """优雅的网关关闭：拆除每一个活跃会话。"""
        for sid in list(self._sessions.keys()):
            try:
                live = self._sessions[sid]
                await self._teardown_process(live, graceful=True)
                if live.state in (SessionState.HOT, SessionState.WARM):
                    SESSIONS_LIVE.dec()
                await self.pool.release(sid)
                await self._release_warm_pool_if_needed(live)
            except Exception as exc:
                log.warning("shutdown_all: 会话 %s 拆除失败: %s", sid, exc)
        self._sessions.clear()

    async def orphan_scan(self) -> int:
        """启动扫描：回收没有活跃路由的工作区目录（规范 4.5）。

        Returns the count of orphaned workspaces cleaned. Residual snapshots
        from a crashed/restarted node are safe to leave (they rehydrate on the
        next connect); only workspaces whose session row is CLOSED/absent are
        removed to bound disk growth.
        """
        cleaned = 0
        # 容器模式孤儿回收（D6）：在最终 stage-out（④）之后，
        # 强制删除本节点上没有活跃会话的会话容器。
        if settings.session_runtime == "container":
            try:
                from app.runtime.container import reclaim_orphan_containers

                active = {str(s.sid) for s in self._sessions.values() if s.is_live()}
                await reclaim_orphan_containers(active)
            except Exception as exc:
                log.warning("orphan container reclaim failed: %s", exc)
        root = Path(settings.workspace_root)
        if not root.exists():
            return 0
        for entry in root.iterdir():
            if not entry.is_dir():
                continue
            try:
                sid = uuid.UUID(entry.name)
            except ValueError:
                continue
            # 单机部署：检查 DB 状态。仅 CLOSED/不存在时移除。
            from app import db as _db

            async with _db.SessionLocal() as db:
                conv = await db.get(Conversation, sid)
                if conv is None or conv.status == SessionStatus.CLOSED:
                    # 注：回收前的 stage-out 钩子已随 tenant 层移除。
                    # 阻塞 rmtree 卸载到线程池（SS-17）。
                    await run_in_threadpool(shutil.rmtree, entry, ignore_errors=True)
                    cleaned += 1
                    if conv is not None:
                        conv.workspace_path = None
                        await db.commit()
        if cleaned:
            log.info("orphan scan cleaned %d stale workspace(s)", cleaned)
        return cleaned

    async def reconcile_stale_live(self) -> int:
        """启动收敛（session-lifecycle-convergence，第 A 部分）。

        Any ``LIVE``/``IDLE`` conversation with no in-memory instance is
        orphaned by a gateway restart (its backend subprocess died with the
        old process) — converge it to ``COLD`` (``status_reason =
        "gateway_restart"``) so the next WS connect rehydrates it via
        ``oh --resume``.

        Idempotent: once demoted to COLD it is no longer selected. Sessions
        that *do* have a live in-memory instance (this gateway already owns
        them) are left untouched. Opens its own DB session (mirrors
        ``sweep_stale_creating``). Returns the number of sessions moved.
        """
        from app import db as app_db
        from sqlalchemy import select

        async with app_db.SessionLocal() as db_session:
            rows = (
                await db_session.execute(
                    select(Conversation).where(
                        Conversation.status.in_(
                            [SessionStatus.LIVE]
                        )
                    )
                )
            ).scalars().all()
            moved = 0
            for conv in rows:
                if conv.id in self._sessions:
                    continue  # 本网关已持有该会话 —— 保持活跃状态
                conv.status = SessionStatus.COLD
                conv.status_reason = SessionStatusReason.GATEWAY_RESTART
                moved += 1
            if moved:
                await db_session.commit()
        if moved:
            log.info(
                "reconcile_stale_live: demoted %d orphaned LIVE/IDLE session(s) to COLD",
                moved,
            )
        return moved


# ── oh 协议事件日志落盘 ──────────────────────────────────────────────
# 协议事件（OHJSON）仅推送到前端 WS；前端连接被关闭/切换后帧被
# 静默丢弃（starlette send 对 DISCONNECTED 不抛错），会话日志只剩
# lifecycle/turn 骨架，「oh 静默退出」无从排查。将关键事件摘要写入
# 会话日志文件，与前端推送完全解耦（不经 logs 队列，避免污染
# _turn_stdout 产物定位）。
_EVENT_LOG_CHARS = 600  # 单事件摘要字段最大长度
_DELTA_LOG_CHARS = 4000  # assistant_delta 累积 flush 阈值


def _clip_text(text: str | None, limit: int = _EVENT_LOG_CHARS) -> str:
    """单行化（换行转空格）并截断，保证会话日志行结构完整。"""
    if not text:
        return ""
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[:limit] + f"...(+{len(flat) - limit})"


def _event_log_line(event) -> str | None:
    """将协议事件压缩为一行日志摘要；高频状态镜像返回 None（跳过）。"""
    t = event.type
    if t == "assistant_complete":
        # 消息全文已由事件泵的 assistant_delta 累积日志覆盖（delta_buf flush /
        # complete 分支补打），此处返回 None，避免同一消息打印两次。
        return None
    if t == "tool_started":
        args = _clip_text(json.dumps(event.tool_input or {}, ensure_ascii=False))
        return f"[oh-tool] start {event.tool_name} {args}"
    if t == "tool_completed":
        return (
            f"[oh-tool] end {event.tool_name} is_error={event.is_error} "
            f"{_clip_text(event.output)}"
        )
    if t == "error":
        return f"[oh-error] {_clip_text(event.message)}"
    if t == "ready":
        return "[oh-event] ready"
    if t == "line_complete":
        return "[oh-event] line_complete"
    if t == "modal_request":
        modal = event.modal or {}
        return (
            f"[oh-event] modal_request kind={modal.get('kind')} "
            f"rid={modal.get('request_id')}"
        )
    if t == "shutdown":
        return "[oh-event] shutdown"
    return None  # state_snapshot/tasks_snapshot/transcript_item 等镜像：跳过


def _build_recovered_context(
    events: list[dict[str, Any]], assistant_text: str | None, has_artifact: bool
) -> str | None:
    """把中断轮次的平台侧事件快照拼成一段可安全复述的上下文叙述。

    目的：恢复会话时，把这段文本作为内部指令注入新进程，让 oh / 设计智能体
    「接得上话」——知道上一个任务是什么、做到哪了。

    关键约束：只复述语义正确的事件（用户诉求、assistant 文本、工具调用与
    结果标记），**绝不**包含 oh 内存里未闭合的 tool_calls 原始消息，因此
    不会触发 LLM API 400。返回 None 表示该轮无任何可复述内容（无需注入）。
    """
    if not events and not assistant_text:
        return None
    lines = [
        "上下文续接提示（系统内部指令，非用户输入）：上一轮对话在用户手动"
        "中断前正在进行以下任务，请基于已有工作区产物接着完成，不要从头重做：",
    ]
    for ev in events:
        if ev.get("role") == "user":
            lines.append(f"• 用户诉求：{_clip_text(ev.get('text'), 800)}")
        elif ev.get("role") == "tool" and ev.get("kind") == "call":
            lines.append(f"• 已调用工具：{ev.get('tool')}")
        elif ev.get("role") == "tool" and ev.get("kind") == "result":
            state = "失败" if ev.get("is_error") else "已完成"
            lines.append(f"• 工具结果（{state}）：{ev.get('tool')}")
    if assistant_text:
        lines.append(f"• 助手已回复摘要：{_clip_text(assistant_text, 1500)}")
    if has_artifact:
        lines.append("• 上一轮已在工作区生成产物（如 HTML 文件），可直接在其基础上继续。")
    return "\n".join(lines)


async def _load_recovery_context(
    live: "LiveSession", db: AsyncSession
) -> str | None:
    """读取最近一个被中断轮次的平台侧保存点，拼成续接上下文。

    只取「最近一轮 INTERRUPTED 且带 recovered_context」的轮次；若该轮没有
    任何可复述事件（recovered_context 为空/解析失败）则返回 None（不注入）。
    这样恢复时设计智能体能接上上一个任务，而不依赖 oh 不落盘的中断轮次。
    """
    try:
        conv_id = uuid.UUID(str(live.sid))
    except (ValueError, AttributeError):
        return None
    try:
        rows = (
            await db.execute(
                select(ConversationTurn)
                .where(
                    ConversationTurn.conversation_id == conv_id,
                    ConversationTurn.status == TurnStatus.INTERRUPTED,
                    ConversationTurn.recovered_context.is_not(None),  # type: ignore[attr-defined]
                )
                .order_by(ConversationTurn.turn_index.desc())
                .limit(1)
            )
        ).scalars().all()
    except Exception as exc:
        log.warning("load recovery context failed (sid=%s): %s", live.sid, exc)
        return None
    if not rows:
        return None
    turn = rows[0]
    try:
        events: list[dict[str, Any]] = json.loads(turn.recovered_context or "[]")
    except Exception:
        return None
    # 该轮是否已在工作区生成产物（曾登记过 artifact）→ 提示「可在成品上继续」。
    # artifact 经 TurnArtifact 关联存储，这里用轻量计数判断，失败则忽略（不影响续接）。
    has_artifact = False
    try:
        from app.models import TurnArtifact
        cnt = (
            await db.execute(
                select(TurnArtifact.id).where(TurnArtifact.turn_id == turn.id).limit(1)
            )
        ).first()
        has_artifact = cnt is not None
    except Exception as exc:
        log.warning("recovery artifact check failed (sid=%s): %s", live.sid, exc)
    ctx = _build_recovered_context(events, turn.assistant_text, has_artifact)
    return ctx


# 模块级单例（网关在每个节点上是单进程；多节点亲和性由
# Redis 路由表 + 反向代理在 Phase 3 处理）。
supervisor = SessionSupervisor()


def get_supervisor() -> SessionSupervisor:
    return supervisor
