"""会话生命周期编排器 —— 整个 oh 协议桥的核心。

职责
  - 管理所有活跃会话注册表（LiveSession 字典）
  - 驱动完整生命周期：创建 → LIVE ⇄ IDLE → COLD → (--resume) → LIVE
  - 单写入者串行 turn 执行 + 崩溃隔离 + turn 超时 + 空闲驱逐
  - 每轮对话产物注册（轮次行 artifacts 列）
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
from app.stats.queries import has_artifact_clause
from app.db.models import (
    Conversation,
    ConversationTurn,
    SessionStatus,
    SessionStatusReason,
    SessionType,
    TurnStatus,
)
from app.plugins.registry import get_skill_config
from app.plugins.frontend.edit_mode import (
    PROMPT_MARKER as EDIT_PROMPT_MARKER,
    build_edit_mode_prompt,
)
from app.plugins.frontend.generation_modes import build_generation_mode_prompt
from app.observability.metrics import SESSIONS_LIVE, track_turn
from app.core import credentials
from app.session import logs as log_stream
from app.session.errors import (
    BackendCrashed,
    SessionBusy,
    SessionNotFound,
    TurnCapExceeded,
)
from app.session.live_session import LiveSession
from app.session.turn import TurnHandler

# 产物时间窗容差（秒）：只用于抵消文件系统 mtime 的秒级截断（mtime 向下
# 取整，可能比轮次开始时间小不到 1 秒）。backend 与池容器同机、共用宿主
# 时钟，不存在时钟偏差 —— 容差不能放大（如 60s），否则上一轮刚写完的产物
# 会在紧接着的下一轮（间隔 < 容差）被重新认作本轮产物。
_ARTIFACT_CLOCK_SKEW = 2.0


def _turn_since(turn: ConversationTurn) -> float | None:
    """本轮产物的时间下界（轮次开始时间 - mtime 截断容差）。

    产物定位只认本轮期间被写入/修改的文件：无此下界时，上一轮遗留的产物
    （一直留在工作区、mtime 不再变化）会被之后每个「只是对话、没改文件」
    的轮次重新登记成本轮产物 —— 多轮预览条与卡片重复出同一个文件。
    """
    started = getattr(turn, "started_at", None)
    if started is None:
        return None
    try:
        return started.timestamp() - _ARTIFACT_CLOCK_SKEW
    except Exception:
        return None


def _model_arg(args: list[str]) -> str | None:
    """取 ``--model`` 的取值；缺失或悬空（无取值）返回 None。"""
    for i, arg in enumerate(args):
        if arg == "--model" and i + 1 < len(args):
            return str(args[i + 1])
    return None


def _set_model_arg(args: list[str], model: str) -> list[str]:
    """把 ``--model`` 改写为 ``model``（原本缺失则追加），其余参数顺序不变。"""
    out: list[str] = []
    replaced = False
    i = 0
    while i < len(args):
        if args[i] == "--model":
            if i + 1 < len(args):
                out += ["--model", model]
                replaced = True
                i += 2
                continue
            i += 1  # 悬空 --model（无取值）：丢弃脏参数，末尾统一追加
            continue
        out.append(args[i])
        i += 1
    if not replaced:
        out += ["--model", model]
    return out

from app.session.recovery_context import (
    _DELTA_LOG_CHARS,
    _INTRANET_NOTICE,
    _REQUIREMENT_DOC_HINT,
    _SECURITY_NOTICE,
    _TOOL_CALL_GUARD,
    _build_recovered_context,
    _clip_text,
    _event_log_line,
    _load_recovery_context,
    _merge_system_prompt,
)
from app.core.adapter import ProtocolAdapter
from app.core.artifacts import (
    ArtifactMeta,
    locate_output_file,
    probe_output_async,
)
from app.session.lifecycle import IllegalTransition, SessionState, is_live_process, transition
from app.pool.admission import (  # noqa: F401
    CapacityFullError,
    ContainerPool,
    LoginQuotaExceeded,
    PoolAdmissionError,
)
from app.runtime.factory import BackendProcessError, derive_session_id
from app.core.protocol import BackendEvent
from app.runtime.factory import BackendRuntime
from app.storage.s3 import storage_for_kind

# 预暖池延迟单例（非预暖池模式不引入 Docker 依赖）
async def _ensure_warm_pool():
    """复用 manager 全局单例（服务启动时已 initialize，避免重复创建容器）。"""
    from app.pool.manager import get_warm_pool

    return await get_warm_pool()

log = logging.getLogger(__name__)


class SessionSupervisor(TurnHandler):
    """进程内注册表 + 生命周期驱动器。"""

    def __init__(self) -> None:
        self._sessions: dict[uuid.UUID, LiveSession] = {}
        # 租户配额检查 + 创建串行化锁（SS-3）：防止 TOCTOU 竞争
        self.quota_lock = asyncio.Lock()
        # 槽位池：唯一准入点，其 check-and-claim 在事件循环中原子执行
        self.pool = ContainerPool(
            evict_one=self._evict_longest_idle,
            evict_login_name_idle=self._evict_login_name_idle,
        )
        # 按 sid 的注册锁（SS-4）：COLD 重连时只有一个 WS 客户端触发恢复
        self._registration_locks: dict[uuid.UUID, asyncio.Lock] = {}
        # 按租户的驱逐锁：防止并发切换请求对同一会话双重驱逐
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

    def is_busy(self, sid: uuid.UUID | str) -> bool:
        """该会话此刻是否有轮次正在生成（跨标签页/连接的全局权威判据）。

        busy 挂在 LiveSession 上、与哪个 WS 连接无关：只要任一处（含另一标签页）
        正在跑轮次即为 True。用于「切走/新建让位」跳过正在生成的会话，避免
        同用户多标签页静默打断他页正在生成的会话。
        """
        try:
            key = uuid.UUID(str(sid)) if not isinstance(sid, uuid.UUID) else sid
        except (ValueError, AttributeError):
            return False
        live = self._sessions.get(key)
        return bool(live and live.busy)

    @staticmethod
    def _is_turn_running(live: LiveSession) -> bool:
        """轮次是否真正在跑：busy，或 turn task 尚未结束。

        不能只看 `_turn_task is not None`：turn_complete 后消费端退出、生成器
        收尾可能滞后，task 已是 done 但引用尚未清空。把它当运行中会让空闲
        驱逐误入后台分支，之后无人再排计时，槽位永久占用。
        """
        task = live._turn_task
        return live.busy or (task is not None and not task.done())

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

    def busy_sessions_for_login(self, login_name: str) -> list[LiveSession]:
        """该登录名下所有「正在生成」的 live 会话（跨标签页、跨模块）。

        busy 挂在 LiveSession 上，与哪个 WS 连接无关：另一标签页、另一台设备
        用同一登录名发起的轮次同样可见 —— 通知中心的呼吸红点据此判断
        「本账号此刻有对话在跑」，而不是只看当前页签内存里的状态。

        进程内 ``--workers 1`` 单例，本方法是该判据的唯一来源；改成多 worker
        部署时须改为跨进程共享（如独立心跳表），当前部署形态下不适用。
        """
        return [
            s
            for s in self._sessions.values()
            if s.login_name == login_name and s.is_live() and s.busy
        ]

    def has_generating_session_for_login(self, login_name: str) -> bool:
        """该登录名下是否存在「正在生成」的 live 会话（全局权威判据）。

        用于新建被并发拒绝时的快速判定：若占用槽位的是生成中的会话，空闲让位
        （yield_for_login(force=False)）永远归还不了它 —— 无需空等让位窗口
        （最长 8s）再回冲突码，直接即时返回让前端秒弹「确认中止会话」。
        """
        return bool(self.busy_sessions_for_login(login_name))

    def find_busy_occupant_for_login(
        self, login_name: str, *, exclude_sid: uuid.UUID | str | None = None
    ) -> LiveSession | None:
        """该登录名下「正在生成」且占用并发槽位的 live 会话（切换/新建预检用）。

        ``tenant_max_concurrent=1`` 按 login_name 全局计（跨模块）：切换目标虽属本
        模块，但占用者可能在**其他模块**（本模块会话列表看不到）。供
        ``GET /v1/sessions/occupant`` 预检，前端据此弹「另一模块会话正在生成」确认，
        授权后对该 sid ``deactivate(force)`` 再进入目标会话。``exclude_sid`` 排除切换
        目标自身（切到正被别处生成的会话时，它不当作占用者）。严格按 login_name
        隔离，绝不返回他人会话。
        """
        excl: uuid.UUID | None = None
        if exclude_sid is not None:
            excl = (
                uuid.UUID(str(exclude_sid))
                if not isinstance(exclude_sid, uuid.UUID)
                else exclude_sid
            )
        for s in self._sessions.values():
            if s.login_name == login_name and s.is_live() and s.busy and s.sid != excl:
                return s
        return None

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
                # 后端启动失败/恢复失败收敛为 COLD 行供可重试；
                # 调用方的 `db` 可能已失效，因此使用全新会话。
                from app.runtime.factory import BackendProcessError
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
        # 准入上限与物理容量自动一致：warm_pool = 池容器数（见 pool.admission）
        from app.pool.admission import effective_max_live_sessions

        return effective_max_live_sessions()

    # --- 创建会话 ------------------------------------------------------------

    async def create_session(
        self,
        *,
        db: AsyncSession,
        login_name: str,
        session_type: SessionType | None = None,
        generation_mode: str = "default",
        permission_policy: str | None = None,
        extra_args: list[str] | None = None,
        user_name: str = "",
        linked_org_name: str = "",
        extra_oh_args: list[str] | None = None,
    ) -> Conversation:
        """创建会话：DB 行 + 持久化工作空间 + 启动子进程。

        session_type 决定加载哪个设计技能，会话生命周期内不可变（一会话一技能）。
        session_id 在启动前从 cwd 推导，确保 --resume 可用。
        login_name / user_name / linked_org_name：GUIP 用户身份（内网环境真实值，dev 时为空）。
        """
        # 解析技能专属配置。
        st = session_type or SessionType.DESIGN_TASTE_FRONTEND
        skill_cfg = get_skill_config(st)
        if generation_mode != "default" and st is not SessionType.DESIGN_TASTE_FRONTEND:
            raise ValueError("仅 UI 原型会话支持 PC 端或移动端生成规范")
        if permission_policy is None:
            permission_policy = skill_cfg.default_permission_policy
        # 合并 skill 的 extra args 与用户提供的 args（用户 args 在后，优先级更高）。
        # extra_oh_args 是前端模型切换通道①发出的实际字段名（--model <name> 等）。
        merged_extra_args = list(skill_cfg.extra_args) + (extra_args or []) + (extra_oh_args or [])
        # 自建 / OpenAI 兼容网关接入：若用户指定了 --model 且网关已配置（非占位），
        # 则自动注入网关的 --base-url / --api-format / --api-key（模型名由网关按
        # --model 路由，三者共用同一网关与密钥）。幂等：仅当尚未显式指定时追加。
        merged_extra_args = self._apply_model_gateway(merged_extra_args, session_type=st)
        # 三个状态落在两个独立过滤器上：自由生成（default）两段都为 None，
        # 只剩技能身份 + 平台护栏；PC/移动生成只填模式段；编辑会话只填编辑段。
        # 「互斥」指两者不会同时非 None，不是指总有一段生效。
        generation_prompt = await run_in_threadpool(
            build_generation_mode_prompt, generation_mode
        )
        if generation_prompt:
            merged_extra_args = _merge_system_prompt(
                merged_extra_args,
                f"generation-mode:{generation_mode}",
                generation_prompt,
            )
        # 存量页面编辑：注入「改造既有页面」的规范（references/edit.md）。
        # 它要求「只改提及的部分、不要整体重做」，与从零生成的取向相反，
        # 所以不能和模式段共存 —— 靠 schemas / 本函数的模式校验保证。
        edit_prompt = await run_in_threadpool(build_edit_mode_prompt, st)
        if edit_prompt:
            merged_extra_args = _merge_system_prompt(
                merged_extra_args, EDIT_PROMPT_MARKER, edit_prompt
            )
        # 系统提示词增强：注入 --append-system-prompt，幂等合并（含标记跳过）。
        # ① 工具调用护栏：约束模型不要发出空参数的工具调用
        #（openharness 0.1.9 对空 arguments 静默降级为 {}，会触发
        # FileWriteTool 校验失败并拖长 turn），并要求大文件分批写入。
        # ② 内网环境声明 + 安全要求：告知模型没有外网权限、禁止任何形式的
        # 联网获取（含撰写脚本再执行的迂回），从源头避免其尝试联网
        #（容器 settings.json 的 denied_* 只是事后拦截，模型不知情时仍会
        # 反复尝试并拖长轮次）。与容器侧开关 OPENHARNESS_DENY_NETWORK 一致：
        # 显式放行时不再声明禁网，避免与实际能力矛盾。
        # ③ 需求文档解析提示：用户消息中标注需求文档路径时调用
        # read-document 技能解析上传文档（池容器恒携带该技能）。
        merged_extra_args = _merge_system_prompt(
            merged_extra_args, "tool-call-guard", _TOOL_CALL_GUARD
        )
        if os.getenv("OPENHARNESS_DENY_NETWORK", "true").strip().lower() not in (
            "false",
            "0",
            "no",
            "off",
        ):
            merged_extra_args = _merge_system_prompt(
                merged_extra_args, "intranet-notice", _INTRANET_NOTICE
            )
            merged_extra_args = _merge_system_prompt(
                merged_extra_args, "security-notice", _SECURITY_NOTICE
            )
        merged_extra_args = _merge_system_prompt(
            merged_extra_args, "requirement-doc-hint", _REQUIREMENT_DOC_HINT
        )
        sid = uuid.uuid4()
        # 工作区按技能模块分层（模块隔离）：{workspace_root}/{module}/{uuid}
        cwd = Path(settings.workspace_root) / skill_cfg.workspace_base_name / str(sid)
        # 在获取槽位之前推导原生快照 id，使其在 spawn 时
        # 对后端环境变量（OH_SESSION_ID）可用 ——
        # 桩代码模拟 OpenHarness 的对话后快照写入，需要此值。
        session_id = derive_session_id(cwd)
        row_committed = False
        # 准入优先：配额 / 容量 / 驱逐 / 排队在任何副作用之前解析
        # 429/503 拒绝不留下 DB 行、工作空间或分阶段数据
        proc = await self.pool.acquire(
            login_name,
            sid,
            cwd=cwd,
            permission_mode=permission_policy,
            # 统一传递 derive 快照 id：warm_pool 容器内 OH_SESSION_ID /
            # MinIO 存档 key 均以此为准，与 rehydrate 路径（live.session_id）
            # 一致，避免同一会话两套存档前缀。
            session_id=session_id,
            # merged_extra_args 含 --model 及网关注入的 --base-url/--api-key/
            # --api-format，池子 oh 需要它们才能拿到凭据并路由模型
            extra_args=merged_extra_args or [],
            # 容器侧的类型必须与 DB / LiveSession 同源（st）：此前取形参，
            # 未显式传 session_type 时容器得到 "unknown"，工作区会落到
            # workspace/ 而非 design-workspace/，与 cwd 分叉。
            session_type=getattr(st, "value", st),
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
                generation_mode=generation_mode,
                extra_args=json.dumps(merged_extra_args or []),
                expires_at=expires_at,
                user_name=user_name,
                linked_org_name=linked_org_name,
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
            # 归还预暖池物理容器：pool.release 只释放准入槽位，容器本身仍
            # 在 WarmPool 中停留 ACTIVE —— 既不会被 acquire，也无人 release，
            # 每失败一次就永久吃掉一个容器（累积后整节点新建会话报
            # 「无空闲容器可用（池大小=N）」）。_spawn 的失败路径已自行归还，
            # 此处补上它之前的窗口（stage-in / DB / 注册表错误）。
            # live 可能在构造前就失败，故用 locals() 兜底取。
            failed_live = locals().get("live")
            if failed_live is not None:
                await self._release_warm_pool_if_needed(failed_live)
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
        try:
            conv.status = SessionStatus.LIVE
            await db.commit()
            await db.refresh(conv)
        except Exception as exc:
            # 会话此刻已 spawn 成功并注册（SESSIONS_LIVE 已 inc）。若 DB 行停在
            # CREATING 则 resume/activate 都会拒绝它（要求 COLD）→ 幽灵会话，
            # 且持续占用户的日配额。此处用独立会话兜底再写一次状态。
            log.warning(
                "session %s: LIVE 状态回写失败，改用独立会话兜底: %s", conv.id, exc
            )
            try:
                await self._persist_status(conv.id, SessionStatus.LIVE)
            except Exception as exc2:
                log.error(
                    "session %s: LIVE 状态兜底回写仍失败（DB 可能停在 CREATING）: %s",
                    conv.id, exc2,
                )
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
            if existing is not None and (existing.is_live() or existing.busy):
                # 另一客户端已完成 re-arm —— 复用其成果。
                #
                # existing.busy：该会话正在「跨网关模型切换」等重建流程中
                # （turn.py::_model_switch_body 期间 _busy=True，且进程被
                # teardown 后 process=None、state=COLD，故 is_live() 为 False）。
                # 此时若继续 re-arm，会新建 LiveSession 覆盖注册表并 spawn
                # 第二个 oh 进程，与在飞的重建互相踩踏（双进程 / 连接挂到
                # 被孤儿化的旧 live / 池槽位泄漏）。切换流程自身会 rehydrate
                # 并广播 session_ready，此处直接复用即可。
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
        extra_args = self._apply_model_gateway(extra_args, session_type=conv.session_type)
        # 与 create_session 相同的「后端启动前 stage-in」保证。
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
                    error_message="重连导致轮次中断",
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
        from app.runtime.factory import BackendProcessError

        try:
            decision = await recovery.resolve_for_conversation(
                conv.session_type,
                conversation_id=str(conv.id),
            )
            await self._spawn(
                live, resume=decision is recovery.ResumeDecision.RESUME
            )
        except (BackendProcessError, recovery.RecoveryFailedError, LoginQuotaExceeded):
            # 失败状态机：当活跃实例始终无法完成启动时
            # （后端启动失败 / 恢复失败 / 并发配额超限），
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

    def _apply_model_gateway(
        self, args: list[str], *, session_type: SessionType | str | None = None
    ) -> list[str]:
        """把 --model <name> 映射到模型网关（每模型独立 base_url/api_key）。

        MODELS 注册表为唯一配置源：按 --model 名精确匹配注册表条目，注入该
        模型专属的 base_url / api_key / api_format —— 不同模型可共用同一 URL，
        也可各自独立指向不同提供商。未匹配（模型不在注册表）时不注入网关
        参数，由 oh 回退容器级默认（settings.json 的 default_model）。
        由后端注入（不走前端白名单，避免泄露内部 URL / 密钥）。

        幂等：仅当 args 中尚不存在 --base-url / --api-key 时才追加，避免覆盖
        显式参数。条目 URL 为占位（TODO）或空时不注入。

        入口处先按注册表规范化模型名（``Settings.resolve_model_name``）：指定
        session_type 时仅在该界面允许的模型列表内解析与兜底。
        """
        st = getattr(session_type, "value", session_type)
        resolved = settings.resolve_model_name(_model_arg(args), session_type=st)
        if resolved:
            args = _set_model_arg(args, resolved)
        model_name = _model_arg(args)
        if not model_name:
            return args
        entry = settings.get_model(model_name)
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

        活跃槽位通过池获取 —— 既可由调用方（create 路径预获取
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
            # 值）——容器内 OH_SESSION_ID / MinIO 存档 key / --resume 均
            # 以此为准（admission 优先取 backend_kwargs 的 session_id），
            # 与 create 路径保持一致，避免存档 key 错位。
            # env_overrides 经 /activate 注入容器 env_vars。
            proc = await self.pool.acquire(
                live.login_name,
                live.sid,
                cwd=live.cwd,
                permission_mode=live.permission_policy,
                session_id=live.session_id,
                extra_args=live.extra_args,
                session_type=live.session_type.value if live.session_type else "unknown",
                env_overrides=self._backend_env(live.login_name, live.session_id),
            )
        live.process = proc
        # 预暖池槽位索引提前登记到 live（而非挂在 process 上）：
        # teardown 会把 process 置 None，若索引只在 process 上，后续
        # _release_warm_pool_if_needed 将无法归还容器（池耗尽根因）。
        live.warm_pool_index = getattr(proc, "warm_pool_index", None)
        # 登记会话所在池容器：会话日志行据此附加 [pool=容器名] 标识
        #（仅预暖池模式有 _slot；process/container 模式跳过，日志不带 pool）。
        _slot = getattr(proc, "_slot", None)
        if _slot is not None:
            log_stream.bind_container(str(live.sid), _slot.container_name)
        spawn_t0 = time.monotonic()
        try:
            await proc.start()
            adapter = ProtocolAdapter(proc)
            await adapter.start()
        except BaseException:
            # 启动失败同样归还预暖池容器槽位（归还链），否则容器
            # 永久 ACTIVE → 池耗尽（“无空闲容器可用”）。
            await self.pool.release(live.sid)
            await self._release_warm_pool_if_needed(live)
            raise

        activate_ms = int((time.monotonic() - spawn_t0) * 1000)
        model_name = self._current_model(live) or "default"
        session_type_val = getattr(live.session_type, "value", live.session_type)
        await log_stream.log_event(
            str(live.sid), "info",
            f"[lifecycle] backend process started (runtime=warm_pool, "
            f"login={live.login_name}, type={session_type_val}, "
            f"model={model_name}, policy={live.permission_policy}, "
            f"resume={resume}, activate_ms={activate_ms})",
        )

        live.adapter = adapter
        live.state = transition(live.state, SessionState.WARM) if resume else SessionState.WARM
        SESSIONS_LIVE.inc()

        # 将诊断日志排入带界的 Redis 流。
        live._log_task = asyncio.create_task(self._drain_logs(live))
        # 消费启动事件（ready/state_snapshot/tasks_snapshot），防止它们
        # 泄露到首轮对话的事件流中。硬失败约定：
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
            await self.pool.release(live.sid)  # idempotent slot release 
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
        adapter = live.adapter
        if adapter is None or live.process is None:
            raise RuntimeError(
                "等待就绪前会话适配器/进程未初始化"
            )
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        deadline = t0 + timeout
        startup_types = {"ready", "state_snapshot", "tasks_snapshot", "compact_progress"}
        while True:
            remaining = max(0.1, deadline - loop.time())
            try:
                event = await asyncio.wait_for(adapter.events.get(), timeout=remaining)
            except asyncio.TimeoutError:
                log.warning("session %s: no ready event within timeout", live.sid)
                await log_stream.log_event(
                    str(live.sid), "error",
                    f"[lifecycle] backend produced no ready event within {timeout}s",
                )
                if live.process is not None:
                    await live.process.kill_group()
                raise BackendProcessError(
                    "后端启动超时：未在期限内收到就绪事件"
                )
            if event is None:
                # 桥接 EOF 可能是 teardown 打断（驱逐/停用/关闭会先发
                # shutdown 帧再关 WS）而非进程真实启动失败 —— 先区分，
                # 避免把“启动被打断”误报成“启动失败 (exit=-1)”。
                if live.process is None:
                    raise BackendProcessError("后端启动被会话拆除中断")
                if getattr(live.process, "shutting_down", False):
                    await log_stream.log_event(
                        str(live.sid), "info",
                        "[lifecycle] backend startup interrupted by teardown",
                    )
                    raise BackendProcessError(
                        "后端启动被会话拆除中断"
                    )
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
                # 退出码与 oh 启动输出只进日志：recent output 基本是英文日志（还
                # 可能含路径/参数），经 503 detail 或 turn_error 直达用户既读不懂
                # 也是信息泄露。
                raise BackendProcessError("会话启动失败，请稍后重试")
            if event.type == "ready":
                # oh 回报的 model 必须等于会话请求的 --model，不一致写告警
                # （池容器按 settings.json 取模型，profile.last_model 脏值会静默
                # 压过目标模型，见 app/pool/agent.py::_write_oh_settings）。
                await self._warn_model_mismatch(live, event.state)
                # 排出 ``ready`` 之后的启动事件爆发（state_snapshot、
                # tasks_snapshot…）。每个事件短暂带超时等待（非纯
                # 非阻塞排空），消除竞态：reader task 在高负载下尚未
                # 将爆发事件入队时，泄露的快照将以 stray "event" 帧
                # 的形式泄露到首轮对话中。
                # 在第一个非启动事件处停止，或在宽容超时后停止。
                while True:
                    try:
                        extra = await asyncio.wait_for(
                            adapter.events.get(), timeout=0.25
                        )
                    except asyncio.TimeoutError:
                        break
                    if extra is None:
                        break
                    if extra.type not in startup_types:
                        # 真正的对话轮次事件在启动排空中到达 ——
                        # 将其放回队列尾部而非丢弃。
                        await adapter.events.put(extra)
                        break
                    if extra.type == "state_snapshot":
                        # 启动爆发里的 state 快照同样校验（ready 与快照间隔内
                        # oh 可能又解析了一次模型）。
                        await self._warn_model_mismatch(live, extra.state)
                # 启动排空完成即就绪：运行时（pump_ready / stream_turn 就绪泵）
                # 直接读标志（ready 事件已被本处消费）。
                live.ready = True
                ready_ms = int((loop.time() - t0) * 1000)
                await log_stream.log_event(
                    str(live.sid), "info",
                    f"[lifecycle] backend ready (ready_ms={ready_ms})",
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
        """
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
        # 模型网关**不在此处注入 env**：网关与凭据由容器 settings.json /
        # credentials.json 按目标模型承载（spawn 前由容器按本次会话的 --model
        # 重写，见 app/pool/agent.py::_write_oh_settings）。原因：OPENAI_BASE_URL /
        # OPENHARNESS_BASE_URL 经 oh 的 _apply_env_overrides 会覆盖配置文件里的
        # base_url，把按模型切换的网关压回默认网关。同理绝不注入
        # OPENHARNESS_MODEL——它无条件覆盖顶层 model，会压回 /model 的切换结果。
        return env

    async def _evict_longest_idle(self) -> bool:
        """池驱逐钩子：将最久空闲的空闲会话驱逐到
        COLD 并释放其槽位。当没有可驱逐对象时返回 False（池随后
        退回到其等待队列）。"""
        candidates = [
            s for s in self._sessions.values()
            if s.is_live()
            # 启动中（未 ready）的会话不能驱逐，与 _idle_evict / _no_activity_watch 一致
            and s.ready
            and not s.ws_connections
            and not s.busy
            and not s.evicting
            # 事件错配时 busy 可能已提前释放，但 turn task 仍在跑；
            # 这种会话不能当空闲驱逐，否则会拆掉正在泵事件的 adapter。
            and s._turn_task is None
            and not s._tearing_down
        ]
        if not candidates:
            return False
        # 闲置最久者优先驱逐；从未进入闲置状态的会话排在最后。
        candidates.sort(key=lambda s: s.idle_since if s.idle_since is not None else float("inf"))
        # 如实上报真正的驱逐结果：重入跳过绝不能
        # 误导池去重试抢占一个从未释放的槽位。
        return await self._evict(candidates[0], reason="pool_capacity")

    async def _evict_login_name_idle(self, login_name: str) -> bool:
        """池登录名配额钩子（session-history-switch D2/D4）：将该登录名
        最久空闲、未挂接的会话降级到 COLD，使切换目标能接管释放的槽位。

        由 per-登录名驱逐锁串行化；候选会在锁下重新扫描，因为并发的
        切换可能已先行完成驱逐。内部驱逐错误会被记录并以 ``False``
        上报，使 ``acquire`` 回退到现有的拒绝/排队路径。
        """
        lock = self._login_name_evict_locks.setdefault(login_name, asyncio.Lock())
        async with lock:
            candidates = [
                s for s in self._sessions.values()
                if s.login_name == login_name
                and s.is_live()
                # 启动中（未 ready）的会话不能驱逐，避免新建/恢复窗口期被并发请求误杀成 503
                and s.ready
                and not s.ws_connections
                and not s.busy
                and not s.evicting
                and s._turn_task is None
                and not s._tearing_down
            ]
            if not candidates:
                return False
            candidates.sort(
                key=lambda s: s.idle_since if s.idle_since is not None else float("inf")
            )
            try:
                return await self._evict(candidates[0], reason="login_quota")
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

    async def _evict(self, live: LiveSession, *, reason: str = "idle / capacity") -> bool:
        """优雅地将一个会话关闭到 COLD（快照保留）。

        当槽位真正被释放时返回 ``True``，在重入调用或不可驱逐状态
        时返回 ``False``（session-history-switch D3）。
        Failure semantics : the ``evicting`` marker is always restored in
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
        evict_t0 = time.monotonic()
        try:
            log.info("evicting session %s to COLD (reason=%s)", live.sid, reason)
            await log_stream.log_event(
                str(live.sid), "info",
                f"[lifecycle] evicting to COLD (reason={reason}, "
                f"state={live.state.value}, ready={live.ready}, "
                f"ws={len(live.ws_connections)}, busy={live.busy})",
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
                # 释放的槽位唤醒池队列头部。
                await self.pool.release(live.sid)
                # DB 状态先于容器归还落地：前端「切走即释放」以服务端自报
                # 非 live 作为"槽位已归还"的唯一放行判据（见 platform/
                # sessionRelease.ts::confirmReleased），故此处的顺序保证
                # 「非 live ⇒ 并发槽位已归还」成立；容器归还（归档 + reset，
                # 秒级）不必再拖着前端等它完成。
                await self._persist_status(live.sid, SessionStatus.COLD)
                await self._release_warm_pool_if_needed(live)
            evict_ms = int((time.monotonic() - evict_t0) * 1000)
            await log_stream.log_event(
                str(live.sid), "info",
                f"[lifecycle] evicted to COLD (reason={reason}, evict_ms={evict_ms})",
            )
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

        摘除注册表先于拆除（顺序语义）：摘除后，拆除期间（存档 + 容器
        reset/归还，秒级）切回本会话的 WS resume 走「本地无会话 + resume」
        的干净 re-arm —— 新 live 独立注册、acquire 排队等旧槽位归还（FIFO），
        与拆除中的旧 live 互不影响。
        """
        live = self.get(sid)
        # 切换即终止：执行中的轮次先按「用户主动中断」语义定格（INTERRUPTED +
        # recovered_context 落库，恢复会话时自动注入续接上下文），再优雅拆除；
        # 无进行中轮次时为无操作（interrupt 自带 RUNNING 守卫）。
        # interrupt 依赖注册表查找（内部 get），必须在摘除之前执行。
        # 保持原有保守语义：只要 busy 或仍有 turn task 引用（含已 done 但终态
        # 落库/收尾未完成的窗口），都先走 interrupt，再由 _evict 拆除。
        if live.busy or live._turn_task is not None:
            try:
                await self.interrupt(sid)
            except SessionNotFound:
                # 已 COLD（adapter 已拆）：无需中断，_evict 同样为无操作。
                pass
        self.remove_live_session(live.sid)
        await self._evict(live, reason="deactivate")

    async def yield_for_login(self, login_name: str, force: bool = False) -> int:
        """新建自动让位（tenant_max_concurrent=1）：停用该登录名全部空闲
        live 会话（快照存 MinIO、槽位释放、降级 COLD 可随时恢复）。

        新建会话被配额拒绝时由创建端点调用 —— 新建即表达切换意图，
        不应要求用户先手动关闭旧会话。缺省跳过正在执行轮次的会话
        （不静默打断进行中的工作，留给创建端点回结构化冲突码供前端
        弹「确认中止会话」）。``force=True`` 时连 busy 会话一并停用（deactivate
        内部会先 interrupt 定格本轮 + 落 recovered_context）——用于用户已在
        确认弹窗授权后新建重试；因并发按 login_name 全局计，会一并中断该
        登录名下其他模块 / 其他前端应用正在生成的会话。返回实际停用数量。
        """
        n = 0
        for sid, live in list(self._sessions.items()):
            if live.login_name != login_name or not live.is_live():
                continue
            if live.busy and not force:
                continue
            try:
                await self.deactivate(sid)
                n += 1
                log.info("session %s: 已自动让位（新建会话触发，force=%s）", sid, force)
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
        # rehydrate 必须镜像同样的逻辑。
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
        # 新 oh 进程/新 adapter：清掉上一生命周期的行状态与拆除标记，否则
        # 新进程的第一条事件会被旧 pending 误判。
        live._tearing_down = False
        live._line_pending = False
        live._line_kind = None
        live._line_started_at = 0.0
        # 重建成功：清零「轮内中断后重建连续失败」计数（stream_turn 早退守卫据此
        # 判定是否短路引导开新会话）。此处是轮内重建与重连 re-arm 两条路径的汇聚点，
        # 单一清零口避免两处重复。
        live._resume_failures = 0

    # --- turn 执行 -----------------------------------------------------------

    async def _register_artifacts(
        self, live: LiveSession, turn: ConversationTurn, db: AsyncSession
    ) -> bool:
        """定位 + 探测 + 持久化本轮产生的产物。

        当登记了产物行时返回 True。
        """
        art_t0 = time.monotonic()
        since = _turn_since(turn)
        stdout_blob = "\n".join(live._turn_stdout)
        # warm_pool 模式下 oh 产物落在池容器命名卷，backend 侧工作区为空，
        # 需经容器控制 API 拉取产物字节（定位+探测在容器内完成）；
        # process/container 模式在本地工作区定位。
        slot = getattr(getattr(live, "process", None), "_slot", None)
        tmp_path: Path | None = None
        try:
            if slot is not None:
                meta, tmp_path, art_name = await self._pull_artifact_from_pod(
                    slot, live, stdout_blob, since
                )
                if tmp_path is None:
                    elapsed_ms = int((time.monotonic() - art_t0) * 1000)
                    await log_stream.log_event(
                        str(live.sid), "info",
                        f"[artifact] turn={turn.turn_index} found=False "
                        f"source=pod since={since} elapsed_ms={elapsed_ms}",
                    )
                    return False
                src = tmp_path
            else:
                try:
                    from app.core.artifacts import artifact_exts

                    # 产物落在 oh 的 project session dir（cwd + sha1 后缀），
                    # 与 pool 容器侧定位保持一致（只扫 cwd 会漏掉产物）。
                    try:
                        extra_roots = (live.cwd.parent / derive_session_id(live.cwd),)
                    except Exception:
                        extra_roots = ()
                    src = locate_output_file(
                        stdout_blob, live.cwd, artifact_exts(live.session_type.value),
                        extra_roots, since,
                    )
                except Exception:
                    elapsed_ms = int((time.monotonic() - art_t0) * 1000)
                    await log_stream.log_event(
                        str(live.sid), "info",
                        f"[artifact] turn={turn.turn_index} found=False "
                        f"source=local since={since} elapsed_ms={elapsed_ms}",
                    )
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
                elapsed_ms = int((time.monotonic() - art_t0) * 1000)
                log.warning("artifact save failed: %s", exc)
                await log_stream.log_event(
                    str(live.sid), "warning",
                    f"[artifact] turn={turn.turn_index} found=True save_failed "
                    f"name={art_name} elapsed_ms={elapsed_ms} err={exc}",
                )
                return False
        finally:
            # warm_pool 分支的临时文件由本方法负责清理
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass
        size_bytes = meta.file_size_bytes if meta else None
        elapsed_ms = int((time.monotonic() - art_t0) * 1000)
        await log_stream.log_event(
            str(live.sid), "info",
            f"[artifact] turn={turn.turn_index} found=True name={art_name} "
            f"size={size_bytes} key={key} elapsed_ms={elapsed_ms}",
        )
        # 产物元数据直接落在轮次行（一轮恰好一个产物），不再建独立表。
        turn.artifacts = {
            "storage_kind": settings.storage_kind,
            "storage_key": key,
            "filename": art_name,
            "file_size_bytes": size_bytes,
            "duration_seconds": meta.duration_seconds if meta else None,
            "resolution": meta.resolution if meta else None,
            "fps": meta.fps if meta else None,
        }
        return True

    async def _prune_artifact_turns(self, live: LiveSession, db: AsyncSession) -> None:
        """按技能保留策略裁剪超额的旧轮次产物（artifacts 列置空 + 删存储对象）。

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
                    select(ConversationTurn).where(
                        ConversationTurn.conversation_id == live.sid,
                        has_artifact_clause(),
                    )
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
        for t in stale:
            art = t.artifacts or {}
            key = art.get("storage_key")
            if not key:
                # 已裁剪或本就无实体：跳过 —— 不重复删除，更不能把「没有产物」的
                # 轮次改写成 {"storage_key": null} 存根（历史成果数虚增的根因）。
                continue
            try:
                storage.delete(key)
            except Exception:
                pass
            # 产物裁剪：删存储对象 + **storage_key 置 None**，其余元数据
            # （filename / 大小 / 时长等）保留 —— "该轮曾生成产物"可考，
            # 成果数（artifact_count）按每轮计数；而轮次历史 / 下载按
            # storage_key 判定现役产物，前端仍只展示最新一轮。
            # 收藏（saved_at / 收藏桶副本）不受产物裁剪影响 —— 收藏文件
            # 在专用桶独立存活，预览/下载走收藏桶路径。
            t.artifacts = {**art, "storage_key": None}
        log.info(
            "会话 %s 按保留策略裁剪 %d 个旧轮次产物（retain=%d）",
            live.sid, len(stale), retain,
        )

    async def _pull_artifact_from_pod(
        self, slot: Any, live: LiveSession, stdout_blob: str,
        since: float | None = None,
    ) -> tuple[ArtifactMeta | None, Path | None, str]:
        """从池容器控制 API 拉取本轮产物字节。

        since 为本轮产物时间下界（容器内定位时用，见 _turn_since）。
        返回 (meta, 临时文件路径, 原始文件名)；未找到/失败时返回 (None, None, "")。
        临时文件由调用方负责删除。
        """
        url = f"{slot.control_url}/artifacts/upload"
        # 会话 ID 必须与容器内 _pod_state 一致：容器激活时写入的是
        # derive 快照 id（live.session_id），而 live.sid 是原始 UUID ——
        # 传错会触发 /artifacts/upload 的 session mismatch 400，产物
        # 定位恒失败，has_artifact 恒 false（前端无预览）。
        payload: dict[str, Any] = {
            "session_id": str(live.session_id or live.sid),
            "stdout": stdout_blob,
        }
        if since is not None:
            payload["since"] = since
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
        # 用户回来了：退出后台运行窗口。不 cancel watchdog —— 它可能正处在
        # interrupt/evict 中途（上限恰好到期），取消会把驱逐一起打断；
        # 让 watchdog 醒来后按 ws_connections/busy 条件自行 no-op 即可。
        live.detached_since = None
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
        # 只要没有连接就启动空闲计时（不依赖 HOT 时序）：冷启动/session_ready
        # 期间状态可能停在 WARM，只认 HOT 会让「启动完成前关页」的会话漏掉
        # 驱逐计时。计时到点后由 _idle_evict 按 busy 决定后台继续还是驱逐。
        if not live.ws_connections and live.state in (
            SessionState.HOT, SessionState.WARM
        ):
            if live.state == SessionState.HOT:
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
            # 宽限内若有新 WS 回连（attach_ws 已取消本计时）不会走到这里。
            if live.ws_connections:
                return
            if live.state not in (SessionState.HOT, SessionState.WARM):
                return
            if not live.ready:
                # 启动中（create/re-arm）关页：不能驱逐，否则 teardown 关闭桥接会让
                # _await_ready 误报 "backend exited during startup"。但也不能丢计时 ——
                # 否则容器就绪后无人回连、槽位永久泄漏。重新排一次；启动失败仍由
                # _await_ready 的启动超时统一收敛。
                live._idle_task = None  # 当前 task 即将结束，先摘自引用
                self._start_idle_timer(live)
                return

            running = self._is_turn_running(live)
            if running and settings.detached_turn_keep_running:
                # 到点仍无人回连但本轮仍在生成：不再中断，转后台继续跑。
                # 轮次结束后由 turn.py 的 finally 重新起空闲计时 → 驱逐；
                # 上限 watchdog 仅在 detached_turn_max_seconds > 0 时启动。
                if live.detached_since is None:
                    live.detached_since = time.monotonic()
                    await log_stream.log_event(
                        str(live.sid), "info",
                        "[lifecycle] detached turn continues in background "
                        f"(turn={live._turn_index})",
                    )
                    self._start_detached_watch(live)
                return

            if running:
                # 旧语义（DETACHED_TURN_KEEP_RUNNING=false）：到点即中断，
                # 定格 INTERRUPTED + recovered_context 后驱逐释放槽位。
                try:
                    await self.interrupt(live.sid)
                except SessionNotFound:
                    # adapter 已拆：无需中断，_evict 同样为无操作。
                    pass
            await self._evict(live, reason="idle_grace")
        except asyncio.CancelledError:
            pass

    def _start_detached_watch(self, live: LiveSession) -> None:
        """为后台轮次起整体上限 watchdog；上限为 0 时不起 task。"""
        if settings.detached_turn_max_seconds <= 0:
            return
        self._cancel_detached_watch(live)
        live._detached_task = asyncio.create_task(self._detached_watch(live))

    def _cancel_detached_watch(self, live: LiveSession) -> None:
        task = live._detached_task
        live._detached_task = None
        if task is None:
            return
        # 无运行中事件循环时（同步收尾 / 测试 teardown）current_task 会抛
        # RuntimeError；此时不存在「自己是 watchdog」的场景，直接取消即可。
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        if task is not current:
            task.cancel()

    async def _detached_watch(self, live: LiveSession) -> None:
        """后台上限到期：仍无连接且仍 busy 才中断，避免误杀已回连/已结束的会话。"""
        try:
            await asyncio.sleep(settings.detached_turn_max_seconds)
            if live.ws_connections:
                return
            if not self._is_turn_running(live):
                return
            elapsed = (
                time.monotonic() - live.detached_since
                if live.detached_since is not None
                else settings.detached_turn_max_seconds
            )
            log.info(
                "session %s: 后台轮次超过上限 %ss（实际 %.0fs），中断并释放槽位",
                live.sid, settings.detached_turn_max_seconds, elapsed,
            )
            await log_stream.log_event(
                str(live.sid), "warning",
                "[lifecycle] detached turn exceeded max duration "
                f"({settings.detached_turn_max_seconds}s, actual {elapsed:.0f}s); "
                "interrupting",
            )
            try:
                await self.interrupt(live.sid)
            except SessionNotFound:
                pass
            await self._evict(live, reason="detached_timeout")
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
                and live.ready  # 启动中（未 ready）会话不驱逐，见 _idle_evict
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
        await self._evict(live, reason="no_activity")

    # --- 清理 / 关闭 ---------------------------------------------------------

    async def close_ws_for_recovery(self, sid: uuid.UUID | str) -> None:
        """会话已收敛为 COLD：通知客户端释放连接，恢复改由用户下一次提交触发。

        COLD 会话的恢复入口只有「新 WS 连接 + resume=true」（见 app/routers/ws.py
        顶部的 COLD 重连分支）；沿用旧连接的客户端只会在已拆除的 adapter 上反复
        失败，故必须主动断开。

        关闭码取 **4001**（无操作驱逐语义：前端冻结自动重连，提交消息时 ``wake()``
        唤醒），而不是 3001。原因：3001 会立刻触发前端带 ``resume`` 自动重连 →
        后端 re-arm，**重新占用该登录的并发槽位并注水数十秒**。崩溃/超时收敛的
        会话往往已经被用户放弃（或用户正在切走 / 新建会话），槽位被它静默抢回后，
        新会话就会撞并发准入 —— 用户侧表现为「明明只有一并发却报超并发」。
        恢复只在用户真正要用这个会话时发生（提交 → wake → 重注水），不抢跑占位。
        """
        try:
            live = self.get(sid)
        except SessionNotFound:
            return
        for conn in list(live.ws_connections):
            # 先发帧再关闭（与无操作驱逐一致）：前端据此记录原因，UI 提示统一由
            # 关闭码 4001 → status=evicted 分支给出。
            try:
                await conn.send_json({"type": "session_evicted", "reason": "cold_recovery"})
            except Exception:  # noqa: BLE001 — best-effort（连接可能已断）
                pass
            try:
                await conn.close(code=4001, reason="session_cold_recovery")
            except Exception:  # noqa: BLE001 — best-effort（连接可能已断）
                pass

    async def _teardown_process(self, live: LiveSession, *, graceful: bool) -> None:
        await log_stream.log_event(
            str(live.sid), "info",
            f"[lifecycle] teardown process graceful={graceful}",
        )
        # 先置拆除标记：事件泵读到后按 INTERRUPTED 收尾，不再消费后续帧。
        live._tearing_down = True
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
        # 会话拆除中：事件泵看到后按 INTERRUPTED 干净退出，不再走 crash 收尾。
        live._tearing_down = True
        # 先 cancel/await 当前轮次消费任务，再拆 adapter。否则 adapter 置空后
        # 事件泵下一轮解引用 live.adapter.events 会抛 NoneType。
        turn_task = live._turn_task
        if (
            turn_task is not None
            and turn_task is not asyncio.current_task()
            and not turn_task.done()
        ):
            turn_task.cancel()
            try:
                # 不用 shield：超时后 wait_for 继续取消 task，避免 task 残留。
                await asyncio.wait_for(turn_task, timeout=2.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
            if not turn_task.done():
                log.warning(
                    "teardown: turn task 未在 2s 内退出 (sid=%s)，继续拆 adapter",
                    live.sid,
                )
        if live._turn_task is not asyncio.current_task():
            live._turn_task = None
        for task_attr in ("_idle_task", "_no_activity_task", "_heartbeat_task", "_log_task", "_detached_task"):
            task = getattr(live, task_attr, None)
            if task is None:
                continue
            if task is asyncio.current_task():
                # 由该 task 自身触发拆除（_idle_evict / _detached_watch → _evict）：
                # 不能 await 自己，也不能自 cancel，摘掉引用即可。
                setattr(live, task_attr, None)
                continue
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            setattr(live, task_attr, None)
        # 取消所有未完成的审批自动拒绝定时器，防止它们在
        # 会话拆除后仍挂起完整的 approval_timeout。
        for _rid, timeout_task in list(live._approval_timeout_tasks.items()):
            if not timeout_task.done():
                timeout_task.cancel()
        live._approval_timeout_tasks.clear()
        # 同时清理等待中的审批 future：拆除后 adapter 已置 None，这些 future
        # 永远不会被 resolve —— 残留会让复用同一 live 重注水后，旧 request_id
        # 的迟到回帧被当作有效请求转发给新进程。
        for _rid, fut in list(live._pending_approvals.items()):
            if not fut.done():
                fut.cancel()
        live._pending_approvals.clear()
        if live.adapter is not None:
            # 唤醒仍阻塞在 events.get() 的泵；配合 _tearing_down 按中断收尾，
            # 而不是让它在 adapter 置空后继续循环。
            try:
                live.adapter.events.put_nowait(None)
            except Exception:  # noqa: BLE001 — best-effort
                pass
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
        终态记录。
        状态收敛为 CLOSED（终结态，不可再激活）；停用（可恢复）走
        ``deactivate``（COLD）。
        """
        live = self.get(sid)
        await self._teardown_process(live, graceful=False)
        if live.state in (SessionState.HOT, SessionState.WARM):
            SESSIONS_LIVE.dec()
        live.state = SessionState.COLD
        # 释放的槽位唤醒池队列头部；已是 COLD 时无操作。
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
        # 删除会话产物文件（轮次行保留供审计，产物列一并清空）。
        # 收藏不受影响：收藏副本在专用桶长期保存，个人空间仍可预览/下载。
        arts = (await db.execute(
            select(ConversationTurn).where(
                ConversationTurn.conversation_id == live.sid,
                has_artifact_clause(),
            )
        )).scalars().all()
        storage = storage_for_kind(settings.storage_kind)
        for t in arts:
            art = t.artifacts or {}
            key = art.get("storage_key")
            if key:
                try:
                    storage.delete(key)
                except Exception:
                    pass
            t.artifacts = None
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
        """启动扫描：回收没有活跃路由的工作区目录。

        Returns the count of orphaned workspaces cleaned. Residual snapshots
        from a crashed/restarted node are safe to leave (they rehydrate on the
        next connect); only workspaces whose session row is CLOSED/absent are
        removed to bound disk growth.
        """
        cleaned = 0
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


# 模块级单例（网关在每个节点上是单进程；多节点亲和性由
# Redis 路由表 + 反向代理在 Phase 3 处理）。
supervisor = SessionSupervisor()


def get_supervisor() -> SessionSupervisor:
    return supervisor
