"""/v1/sessions REST 接口（非 WebSocket 端点）。

- ``POST /v1/sessions`` — 创建会话（带速率限制、配额检查）。
- ``GET /v1/sessions`` — 租户会话列表（分页，含业务字段）。
- ``GET /v1/sessions/{sid}`` — 会话详情。
- ``PATCH /v1/sessions/{sid}`` — 重命名（写入用户自定义标题，仅本人可改）。
- ``DELETE /v1/sessions/{sid}`` — 软删除（标记 deleted，保留对话记录；清理 MinIO 产物与容器资源）。
- ``POST /v1/sessions/{sid}/turns`` — 非 WS 对话轮次回退（忙碌时返回 409）。
- ``GET /v1/sessions/{sid}/turns`` — 历史对话轮次（游标分页，只读模式可用）。
- ``GET /v1/sessions/{sid}/logs`` — 会话诊断日志（尾部读取 / 字节 offset 分页）。
- ``GET /v1/sessions/{sid}/turns/{idx}/artifact`` — 产物下载（支持 Range）。
- ``GET /v1/sessions/{sid}/workspace/files`` — 工作空间文件列表（实时/归档）。
- ``GET /v1/sessions/{sid}/workspace/files/{path}` — 工作空间文件下载。
"""

from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import os
import re
import time
import uuid
from datetime import datetime, time as dt_time, timezone
from pathlib import Path
from typing import Any, AsyncGenerator
from urllib.parse import quote
from app.session.supervisor import _model_arg

log = logging.getLogger(__name__)

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.document_parser import (
    MAX_IMAGE_UPLOAD_SIZE,
    MAX_UPLOAD_SIZE,
    REQ_DIR_NAME,
    ROLE_REQUIREMENT,
    ROLE_SOURCE,
    UPLOAD_ROLES,
    build_attachment_context,
    edit_source_error,
    is_edit_session,
    is_orphan_md,
    is_supported,
    is_supported_image,
    is_supported_source,
    is_uploaded_doc,
    page_source_conflict,
    read_upload_roles,
    read_uploaded_manifest,
    source_files,
    source_role_error,
    write_uploaded_manifest,
)
from app.core.mhtml import MHTML_EXTS, MhtmlError, convert_mhtml
from app.db import get_db
from app.pool.requirement_docs import (
    reconcile_requirement_docs,
    resolve_req_dir,
    resolve_req_dir_with_heal,
)
from app.deps import GuipUserInfo, get_guip_user_info
from app.db.models import (
    Conversation,
    ConversationTurn,
    SessionStatus,
    SessionType,
    TurnStatus,
)
from app.observability.metrics import SESSION_CREATE_DURATION
from app.schemas import (
    ArtifactResponse,
    DeleteResponse,
    ModelTypeInfo,
    SessionCreateRequest,
    SessionListResponse,
    SessionRenameRequest,
    SessionResponse,
    SessionSummary,
    SkillTypeInfo,
    ToolEventResponse,
    TurnListResponse,
    TurnResponse,
    TurnSubmitRequest,
    UploadDocResponse,
)
from app.pool.admission import PoolAdmissionError, LoginQuotaExceeded
from app.session.session_log import (
    DEFAULT_LOG_READ_BYTES,
    MAX_LOG_READ_BYTES,
    SessionLogNotFound,
    SessionLogOffsetError,
    read_session_log,
)
from app.session.supervisor import CapacityFullError, SessionNotFound, get_supervisor
from app.session.turn import _is_model_command
from app.runtime.factory import BackendProcessError
from app.storage.s3 import storage_for_kind
from app.stats.queries import has_artifact_clause

router = APIRouter(prefix="/v1/sessions", tags=["sessions"])

# Content-Disposition 文件名白名单（SS-6）：[\w\-.] 之外的字符会被替换，
# 防止恶意构造的文件名注入头部语法。
_FILENAME_SAFE = re.compile(r"[^\w\-.]")

# 新建会话被并发配额拒绝后的让位等待窗口。旧会话被「中断/切走」触发释放时，
# 它还会处于 busy（轮次定格）或已摘注册表（容器归还中）的收尾态，单次让位
# 必然失败 —— 用户实际只占一个并发，这段时间内报 429 属于误报。窗口内反复
# 让位并最终重试一次创建，让并发释放落地后能自然接管槽位。
_CREATE_YIELD_WAIT_SECONDS = 8.0
_CREATE_YIELD_POLL_SECONDS = 0.5

# SessionStatus → 用户可读中文：枚举值（creating/live/cold/closed）不得直接
# 出现在接口回报里，用户看不懂也无法据此操作。
_SESSION_STATUS_ZH = {
    SessionStatus.CREATING: "创建中",
    SessionStatus.LIVE: "进行中",
    SessionStatus.COLD: "已冷却",
    SessionStatus.CLOSED: "已关闭",
}

MAX_REQ_DOCS = 5

def _sanitize_filename(name: str) -> str:
    return _FILENAME_SAFE.sub("_", name)


def _attachment_disposition(name: str) -> str:
    """attachment 的 Content-Disposition：兼容中文等非 ASCII 文件名。

    `filename=` 只放 **ASCII** 安全回退（HTTP 头必须 latin-1 可编码；原实现用
    _sanitize_filename，其 `[^\\w\\-.]` 中的 `\\w` 在 Python 3 匹配中文等 Unicode
    字符，导致 filename=\"我的作品.html\" 直接含中文 → starlette 以 latin-1 编码
    头部时抛 UnicodeEncodeError（下载 500 根因）。此处改回退名为纯 ASCII）；
    真实文件名（UTF-8）走 RFC 5987 `filename*=UTF-8''<percent-encoded>`，
    浏览器下载时可保留中文名；纯 ASCII 名保持原行为不变。
    """
    fallback = name.encode("ascii", "ignore").decode("ascii")
    if not fallback:  # 全中文文件名 → 通用 ASCII 兜底
        fallback = "artifact"
    # 前缀可能被滤空（如「欢送.html」→「.html」），补一个可读主干
    if fallback.startswith("."):
        fallback = f"artifact{fallback}"
    if name.isascii():
        return f'attachment; filename="{fallback}"'
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"


_ARTIFACT_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    # 单文件组件没有构建步骤，浏览器拿到 text/html 会把 <template> 当正文渲染或直接白屏；
    # 按纯文本返回，预览区、缩略图 iframe 至少能看到源码。
    ".vue": "text/plain; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


def _artifact_content_type(filename: str | None) -> str:
    """按产物扩展名推断 Content-Type。

    显式映射表优先（与前端 AgentRegistry.artifactMediaTypes 对齐）；未命中的
    扩展名交给标准库 mimetypes 猜测，仍未知才回退 application/octet-stream。
    不能统一回退 video/mp4：非视频产物（无扩展名 / .drawio / .txt）以 stream
    模式内嵌时，img/iframe 收到 video/mp4 无法渲染。
    """
    if filename:
        ct = _ARTIFACT_CONTENT_TYPES.get(Path(filename).suffix.lower())
        if ct:
            return ct
        guessed, _ = mimetypes.guess_type(filename)
        if guessed:
            return guessed
    return "application/octet-stream"


def _session_model(conv: Conversation) -> str | None:
    """会话当前生效的模型名（供列表 / 详情展示与前端下拉显示态校正）。

    取会话 ``extra_args``（JSON 字符串数组）里的 ``--model``，再按当前注册表
    规范化：MODELS 是模型唯一事实源，历史会话记录的模型若已下线（不在当前注册表
    内）则对外显示为默认模型 —— 否则会出现「下拉候选里没有它、会话却仍显示为它」，
    而容器内实际用的是默认网关（显示与实际不一致）。未配注册表时原样返回。

    ``--model`` 缺值 / 脏数据（非 JSON、非数组）同样回落到默认模型，不让会话详情
    与列表接口因历史数据 500。
    """
    recorded: str | None = None
    try:
        args = json.loads(conv.extra_args or "[]")
    except (TypeError, ValueError):
        args = None
    if isinstance(args, list):
        for i, arg in enumerate(args):
            if arg == "--model" and i + 1 < len(args):
                recorded = str(args[i + 1])
                break
    st = conv.session_type.value if conv.session_type else None
    return settings.resolve_model_name(recorded, session_type=st)


def _to_response(conv: Conversation, request: Request) -> SessionResponse:
    ws_url = None
    if conv.status != SessionStatus.CLOSED:
        ws_url = f"/v1/sessions/{conv.id}/ws"
    # read_only：终结态（closed）或已软删除的会话仅可查看历史，不可交互。
    # 由生命周期阶段 + deleted 标记派生；deleted 会话虽默认隐藏于列表，
    # 若按 id 直接访问同样为只读。
    read_only = conv.deleted or conv.status == SessionStatus.CLOSED
    return SessionResponse(
        id=conv.id,
        status=conv.status,
        session_type=conv.session_type,
        generation_mode=conv.generation_mode,
        permission_policy=conv.permission_policy,
        title=conv.title,
        model=_session_model(conv),
        turn_count=conv.turn_count,
        # REST 客户端可路由的会话 ID = 主键（uuid4）；`conv.session_id` 是
        # OpenHarness 原生快照 ID（derive_session_id 的 uuid-hex 拼接格式），
        # 仅供内部 resume/MinIO 使用，不能作为路径参数（sid: uuid.UUID）。
        session_id=str(conv.id),
        created_at=conv.created_at,
        last_active_at=conv.last_active_at,
        ws_url=ws_url,
        # 此刻是否有轮次正在生成（全局：任一标签页驱动该会话跑轮次即为 True）。
        busy=get_supervisor().is_busy(conv.id),
        read_only=read_only,
        login_name=conv.login_name,
        user_name=conv.user_name,
        linked_org_name=conv.linked_org_name,
    )


async def _load_owned(
    sid: uuid.UUID, db: AsyncSession, login_name: str
) -> Conversation:
    """加载会话并校验归属（按会话 login_name 过滤）。

    参考 ppt_agent 的用户区分：login_name 由前端传递（X-User-Login-Name 头 /
    WS query param），所有数据访问按该维度隔离；不匹配返回 404
    （不泄露会话存在性）。身份头由中间件/依赖强制非空（缺失 401），
    无空值跳过归属校验的兜底。
    """
    conv = await db.get(Conversation, sid)
    if conv is None or conv.login_name != login_name:
        raise HTTPException(status_code=404, detail="会话未找到")
    return conv


async def _business_fields(conv: Conversation) -> tuple[bool, bool]:
    """统一的 ``(resumable, read_only)`` 映射（session-history-switch D7/D8）
    —— 内部状态映射到前端协议的唯一位置。

    ``read_only``: 终结态（closed）或已软删除（deleted）的会话仅可查看历史，
    不可继续交互。由生命周期阶段 + deleted 标记派生。
    ``resumable``: 非只读，且对于 COLD 会话可由后端本地数据目录重建
    （实际恢复成功与否由 ws.py create_session_from_existing 内部的本地目录
     存在性检查决定；此处仅做粗略的状态级判定）。
    """
    read_only = conv.deleted or conv.status == SessionStatus.CLOSED
    resumable = not read_only
    if resumable and conv.status == SessionStatus.COLD:
        # COLD 会话可由后端本地数据目录重建。
        resumable = True
    return resumable, read_only


# 注意：集合路由注册在 ``/{sid}`` 路由之前——
# ``sid: uuid.UUID`` 转换器本身不会匹配 ""，但此排序使解析显式明确。
@router.get("", response_model=SessionListResponse)
async def list_sessions(
    request: Request,
    status: SessionStatus | None = Query(default=None),
    session_type: SessionType | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> SessionListResponse:
    """会话列表：最新优先，分页，含业务字段。已软删除的会话不在此返回。

    按当前用户（login_name）隔离，仅返回本人的会话；
    ``session_type`` 可选过滤（前端各能力域只展示本域会话）。
    """
    where: list[object] = [
        Conversation.deleted.is_(False),
        Conversation.login_name == user.login_name,
    ]
    if status is not None:
        where.append(Conversation.status == status)
    if session_type is not None:
        where.append(Conversation.session_type == session_type)
    total = (await db.execute(
        select(func.count()).select_from(Conversation).where(*where)
    )).scalar_one()
    convs = (await db.execute(
        select(Conversation)
        .where(*where)
        .order_by(Conversation.created_at.desc())
        .limit(limit)
        .offset(offset)
    )).scalars().all()
    # 标题来源：优先用户自定义标题（conversations.title，随会话行一并取回）；
    # 未重命名的会话回退首轮 prompt 截断 80 字符 —— 仅对缺失标题的会话做一次
    # 批量查询（无 N+1），已重命名的会话不再为其白查 prompt。
    prompt_titles: dict[uuid.UUID, str] = {}
    need_prompt = [c.id for c in convs if not c.title]
    if need_prompt:
        rows = (await db.execute(
            select(ConversationTurn.conversation_id, ConversationTurn.prompt).where(
                ConversationTurn.conversation_id.in_(need_prompt),
                ConversationTurn.turn_index == 0,
            )
        )).all()
        prompt_titles = {cid: prompt[:80] for cid, prompt in rows}
    titles: dict[uuid.UUID, str] = {
        **prompt_titles,
        **{c.id: c.title for c in convs if c.title},
    }
    items = []
    sup = get_supervisor()
    for conv in convs:
        resumable, read_only = await _business_fields(conv)
        items.append(
            SessionSummary(
                session_id=conv.id,
                status=conv.status,
                session_type=conv.session_type,
                generation_mode=conv.generation_mode,
                title=titles.get(conv.id),
                turn_count=conv.turn_count,
                model=_session_model(conv),
                resumable=resumable,
                read_only=read_only,
                busy=sup.is_busy(conv.id),
                created_at=conv.created_at,
                last_active_at=conv.last_active_at,
                login_name=conv.login_name,
                user_name=conv.user_name,
            )
        )
    return SessionListResponse(items=items, total=total, limit=limit, offset=offset)


# ── 并发占用预检（切换/新建前征询）──
# 必须注册在 ``/{sid}`` 之前：``sid: uuid.UUID`` 不匹配 "occupant"，但静态路由
# 优先声明使匹配显式确定（与 /skill-types、/model-types 同一约定）。
@router.get("/occupant")
async def get_busy_occupant(
    exclude: uuid.UUID | None = Query(
        default=None,
        description="排除的会话 id（切换目标）：正被别处生成的目标会话不计为占用者",
    ),
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    """切换/新建预检：本登录名下是否有「正在生成」的会话占用全局并发槽位，
    以及它在哪个模块（session_type）。

    ``tenant_max_concurrent=1`` 按登录名跨模块计，故占用者可能在**其他能力域**
    （本模块列表看不到）。前端据此弹「另一模块会话正在生成」确认，授权后对该
    sid ``deactivate(force)`` 再进入目标会话。严格按 login_name 隔离，不返回他人。
    """
    sup = get_supervisor()
    live = sup.find_busy_occupant_for_login(user.login_name, exclude_sid=exclude)
    if live is None:
        return {"occupant": None}
    conv = await db.get(Conversation, live.sid)
    return {
        "occupant": {
            "session_id": str(live.sid),
            "session_type": (
                live.session_type.value
                if hasattr(live.session_type, "value")
                else str(live.session_type)
            ),
            "title": (conv.title if conv is not None else None),
        }
    }


# ── 技能类型查询 —— 前端选择技能时调用 ──────────────────────────────


@router.get("/skill-types", response_model=list[SkillTypeInfo])
async def list_skill_types() -> list[SkillTypeInfo]:
    """返回所有可用的设计技能类型（供前端技能选择下拉框使用）。

    SkillInfo（展示元信息）与 SkillTypeInfo（接口契约）字段并不一致：
    前者为 type_name/display_name/description/icon，后者要求
    type/display_name/description/default_permission_policy。其中
    default_permission_policy 来自 SkillConfig（按 skill_name 索引，
    内置技能 type_name 与 skill_name 同值），故显式映射而非 **vars 展开。
    """
    from app.plugins.registry import SKILL_REGISTRY, list_skill_types

    result: list[SkillTypeInfo] = []
    for item in list_skill_types():
        config = SKILL_REGISTRY.get(item.type_name)
        result.append(
            SkillTypeInfo(
                type=item.type_name,
                display_name=item.display_name,
                description=item.description,
                default_permission_policy=(
                    config.default_permission_policy
                    if config is not None
                    else "full_auto"
                ),
            )
        )
    return result


@router.get("/model-types", response_model=list[ModelTypeInfo])
async def list_model_types(
    session_type: SessionType | None = Query(
        default=None,
        description="按能力域（如 design-taste-frontend / design-taste-frontend-edit）过滤模型；省略返回全量",
    ),
) -> list[ModelTypeInfo]:
    """返回可选模型列表（MODELS 注册表）。

    前端模型切换下拉据此渲染；value 即传给 oh 的 --model 名称。
    每个模型携带各自的 base_url（不含密钥）及适用 session_types。
    """
    st = session_type.value if session_type is not None else None
    return [
        ModelTypeInfo(
            value=e.name,
            label=e.display_name or e.name,
            description=e.description,
            base_url=e.base_url or None,
            multimodal=e.multimodal,
            session_types=list(e.session_types),
        )
        for e in settings.models_for_session_type(st)
    ]


@router.post("", response_model=SessionResponse, status_code=201)
async def create_session(
    body: SessionCreateRequest,
    request: Request,
    force: bool = Query(
        default=False,
        description="授权中断以新建：本登录名下正生成中的会话（含其他模块 / 其他前端）也先中断再创建；经前端「确认中止会话」后使用",
    ),
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> SessionResponse:
    # E2E 故障注入（受门控，生产默认关闭）。让前端 E2E 测试能够
    # 在不消耗共享容量或修改日配额配置的情况下验证 403/503 创建失败路径。
    if os.environ.get("E2E_FAULT_INJECTION") == "1":
        fault = request.query_params.get("fault")
        if fault == "403":
            raise HTTPException(status_code=403, detail="注入的 403 (e2e)")
        if fault == "503":
            raise HTTPException(
                status_code=503,
                detail="注入的 503 (e2e)",
                headers={"Retry-After": "1"},
            )

    sup = get_supervisor()
    # 登录名以服务端可信头为准（X-User-Login-Name）；中文姓名 / 机构名首选
    # 请求体（头值字符集不支持中文），缺省时回退身份头（兼容旧前端）。
    login_name = user.login_name
    user_name = body.user_name or user.user_name
    linked_org_name = body.linked_org_name or user.linked_org_name
    # 租户级每日创建配额（SS-18），在配额锁（SS-3）下执行。
    # 按 login_name 统计当日创建数（每用户配额，非全局计数）。
    # 并发配额 + 容量检查在 ContainerPool.acquire 内完成：
    # 其 check-and-claim 区域在事件循环内是原子的，无需额外加锁；
    # 在可能排队等待的 create 期间持有锁会将每个租户的创建串行化，
    # 破坏 FIFO 队列语义。
    async with sup.quota_lock:
        if settings.tenant_max_daily > 0:
            day_start = datetime.combine(
                datetime.now(timezone.utc).date(), dt_time.min, tzinfo=timezone.utc
            )
            created_today = (await db.execute(
                select(func.count())
                .select_from(Conversation)
                .where(
                    Conversation.created_at >= day_start,
                    Conversation.login_name == login_name,
                )
            )).scalar_one()
            if created_today >= settings.tenant_max_daily:
                # 结构化错误码：让客户端能区分"配额耗尽"与无权限 403，
                # 无需依赖文本匹配。
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "daily_quota_exceeded",
                        "message": "今日会话配额已用尽",
                    },
                )

    started = time.monotonic()
    conv = None
    for attempt in range(2):
        try:
            conv = await sup.create_session(
                db=db,
                login_name=login_name,
                session_type=body.session_type,
                generation_mode=body.generation_mode,
                permission_policy=body.permission_policy,
                extra_args=body.extra_args,
                user_name=user_name,
                linked_org_name=linked_org_name,
                extra_oh_args=body.extra_oh_args,
            )
            break
        except LoginQuotaExceeded:
            # 未授权 + 占用者是「正在生成」的会话：空闲让位归还不了它，空等让位
            # 窗口（最长 8s）只会拖慢「确认中止会话」弹窗 —— 立即回结构化冲突码，
            # 前端据此即时弹窗征询用户，确认后带 force 重试（届时 yield_for_login(force)
            # 中断占用者）。8s 等待仅保留给「空闲 / 收尾中、有望自动归还」的槽位。
            if not force and sup.has_generating_session_for_login(login_name):
                raise HTTPException(
                    status_code=429,
                    detail={
                        "code": "concurrency_generating_conflict",
                        "message": "上一个会话仍在生成中，是否中止并新建？",
                    },
                )
            # 自动让位（tenant_max_concurrent=1，按 login_name 全局计）：新建即切换
            # 意图 —— 先停用本登录名下空闲的 live 会话（快照可恢复）再重试一次。
            if attempt == 1:
                # 仍被占：占用者必为「正在生成中」的会话（空闲的已被让位）。未授权
                # 时绝不静默打断 —— 回结构化冲突码，前端据此弹「确认中止会话」，
                # 用户确认后带 force=true 重试（届时 yield_for_login(force) 会中断占用者，
                # 含其他模块 / 其他前端应用的会话）。
                if not force:
                    raise HTTPException(
                        status_code=429,
                        detail={
                            "code": "concurrency_generating_conflict",
                            "message": "上一个会话仍在生成中，是否中止并新建？",
                        },
                    )
                raise HTTPException(status_code=429, detail="并发会话配额已用尽")
            # 等待窗口：不能只看 yield_for_login 的返回值 —— 用户「中断/切走」
            # 触发的并发释放（deactivate）也会在窗口内把槽位归还，此时让位返回 0
            # 但槽位已空。故窗口结束一律重试一次创建，由准入层重新裁决。
            deadline = time.monotonic() + _CREATE_YIELD_WAIT_SECONDS
            while True:
                if await sup.yield_for_login(login_name, force) > 0:
                    break
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(_CREATE_YIELD_POLL_SECONDS)
        except PoolAdmissionError as exc:
            # 队列满 / 队列超时：以 Retry-After 回压。
            raise HTTPException(
                status_code=503,
                detail=str(exc),
                headers={"Retry-After": str(exc.retry_after or max(1, int(settings.pool_queue_timeout)))},
            )
        except CapacityFullError:
            # 队列禁用（pool_queue_size=0）：池前快速失败行为。
            raise HTTPException(status_code=503, detail="节点容量已满")
        except BackendProcessError as exc:
            # 后端无法启动（如凭证缺失）——
            # supervisor 内部将会话收敛为 FAILED；向外部暴露 503
            # 并携带业务错误码（而非内部 C1–C4 分类码）。
            raise HTTPException(
                status_code=503,
                detail={"code": "backend_start_failed", "message": str(exc)},
            )
    # 冷启动延迟直方图（WS-D 可观测性）：准入等待 + stage-in + 后端启动。
    SESSION_CREATE_DURATION.observe(time.monotonic() - started)
    return _to_response(conv, request)


# ── 正在生成的会话（通知中心红点数据源）──
# 静态路由，必须声明在 ``/{sid}`` 之前（理由同 /occupant）。
@router.get("/generating")
async def list_generating_sessions(
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    """本登录名下「正在生成」的会话（跨标签页 / 跨设备 / 跨模块）。

    通知中心据此驱动呼吸红点：同一登录名在另一个页签或另一台设备发起轮次时，
    本页签也能看到「有对话在跑」，而不只是发起轮次的那个页签。

    数据源是 supervisor 的 live 会话，**不读** ``conversation_turns.status``：
    进程崩溃时库里会残留 ``running`` 行，读库会让红点永不消失。严格按
    login_name 隔离，不返回他人会话。
    """
    lives = get_supervisor().busy_sessions_for_login(user.login_name)
    if not lives:
        return {"items": []}
    convs = (
        await db.execute(
            select(Conversation).where(Conversation.id.in_([s.sid for s in lives]))
        )
    ).scalars().all()
    titles = {c.id: c.title for c in convs}
    return {
        "items": [
            {
                "session_id": str(s.sid),
                "session_type": (
                    s.session_type.value
                    if hasattr(s.session_type, "value")
                    else str(s.session_type)
                ),
                # 标题可能为空（用户没改过名、首轮 prompt 未回填），前端回退模块名
                "title": titles.get(s.sid),
            }
            for s in lives
        ]
    }


@router.get("/{sid}", response_model=SessionResponse)
async def get_session(
    sid: uuid.UUID,
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> SessionResponse:
    conv = await _load_owned(sid, db, user.login_name)
    return _to_response(conv, request)


@router.patch("/{sid}", response_model=SessionResponse)
async def rename_session(
    sid: uuid.UUID,
    body: SessionRenameRequest,
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> SessionResponse:
    """重命名会话：写入用户自定义标题（纯展示名，不影响对话内容）。

    - 归属校验复用 ``_load_owned``（他人会话 404，不泄露会话存在性）；
    - 标题已在 Schema 层去除前后空白，空串 = 清除自定义标题，列表 / 详情
      回退首轮 prompt（等价于「恢复默认」）；
    - 只更新元数据：不触碰容器资源、WS 通道与生命周期状态，因此**不校验**
      会话是否 live —— 只读（closed）会话同样可重命名，否则历史列表无法
      整理（与 DELETE 的语义边界不同）；
    - 响应返回更新后的会话详情（前端据此校正本地乐观更新）。
    """
    conv = await _load_owned(sid, db, user.login_name)
    conv.title = body.title or None
    await db.commit()
    return _to_response(conv, request)


@router.delete("/{sid}", response_model=DeleteResponse)
async def delete_session(
    sid: uuid.UUID,
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> DeleteResponse:
    conv = await _load_owned(sid, db, user.login_name)
    sup = get_supervisor()
    # 1) 释放底层容器资源（幂等：会话已不在存活态则忽略）。
    try:
        await sup.close(sid, db=db)
    except SessionNotFound:
        pass
    # 2) 清理 MinIO 会话产物对象（轮次行保留，仅删除实际文件）。
    # 收藏不受影响：收藏副本在专用桶长期保存（saved_storage_key），软删后
    # 个人空间仍可预览/下载。
    art_turns = (await db.execute(
        select(ConversationTurn).where(
            ConversationTurn.conversation_id == sid,
            has_artifact_clause(),
        )
    )).scalars().all()
    for t in art_turns:
        art = t.artifacts or {}
        key = art.get("storage_key")
        if key:
            try:
                storage_for_kind(art.get("storage_kind") or "local").delete(key)
            except Exception:  # noqa: BLE001 - 产物清理失败不应阻断软删
                log.warning("删除会话 %s 产物失败: %s", sid, key)
        # 已收藏的轮次保留元数据：个人空间列表（list_saved_artifacts）从
        # turn.artifacts 取标题/文件名/大小，而收藏副本走独立的
        # saved_storage_key（专用桶），不依赖本轮的 storage_key。
        # 清空会让已收藏条目显示为无标题、无文件名。
        if t.saved_at is None:
            t.artifacts = None
    # 3) 会话归档一并清理（容器内存档 key 以 derive session_id 为准，
    # 与 SessionStore 的 {login_name}/{sid} 布局一致）。
    try:
        from app.store.session import SessionStore

        store = SessionStore()
        await store.delete_session(
            conv.login_name, conv.session_id or str(conv.id),
            session_type=conv.session_type.value if conv.session_type else None,
        )
    except RuntimeError:
        pass  # MinIO 未配置：无归档可清理
    except Exception:  # noqa: BLE001
        log.warning("删除会话 %s 归档失败", sid)
    # 4) 软删除：仅标记 deleted，保留对话与文件元数据（仍可按 id 回看）。
    # 不覆盖 status —— 生命周期状态保持不变，deleted 才是删除的权威信号，
    # 与 status 解耦（"已删除"由 deleted 独立承载）。
    conv.deleted = True
    await db.commit()
    return DeleteResponse(
        session_id=sid,
        status=conv.status,
        deleted=True,
        message="会话已删除",
    )


def _decode_turn_tool_events(tool_events: str | None) -> list[ToolEventResponse]:
    """解析轮次行 ``tool_events`` JSON 列为响应模型列表。

    列内容为裁剪后的事件数组（``append_turn_event`` 累积、``_tool_events_json``
    落库），元素：``{"role","kind","tool","input"|"output","is_error","truncated"}``。
    损坏内容降级为空列表 —— 过程明细是增强信息，绝不能阻断轮次列表返回。
    """
    if not tool_events:
        return []
    try:
        raw = json.loads(tool_events)
    except (TypeError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    items: list[ToolEventResponse] = []
    for seq, ev in enumerate(raw):
        if not isinstance(ev, dict):
            continue
        kind = str(ev.get("kind") or "")
        payload: dict[str, Any] | None = None
        if kind == "call" and ev.get("input") is not None:
            payload = {"input": ev["input"]}
        elif kind == "result" and ev.get("output"):
            payload = {"output": ev["output"]}
        items.append(
            ToolEventResponse(
                seq=seq,
                kind=kind,
                tool_name=str(ev.get("tool") or ""),
                is_error=bool(ev.get("is_error")),
                payload=payload,
                truncated=bool(ev.get("truncated")),
            )
        )
    return items


@router.get("/{sid}/logs")
async def get_session_logs(
    sid: str,
    tail_lines: int | None = Query(default=None, ge=1, le=5000),
    offset: int | None = Query(default=None, ge=0),
    max_bytes: int = Query(default=DEFAULT_LOG_READ_BYTES, ge=1024, le=MAX_LOG_READ_BYTES),
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """返回 data/logs/{sid}.log 的纯文本片段，sid 可为会话 UUID 或前端任务 ID。"""
    try:
        conversation_id = uuid.UUID(sid.split(":", 1)[0])
    except ValueError:
        raise HTTPException(status_code=400, detail="会话 ID 或任务 ID 格式不正确")
    # 保留上方 get_guip_user_info 鉴权（仍需携带 X-User-Login-Name），
    # 但放开跨用户归属限制，便于运维/排查人员用固定账号按任务 ID 查询日志。
    conv = await db.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="会话未找到")
    try:
        page = await run_in_threadpool(
            read_session_log,
            str(conversation_id),
            tail_lines=tail_lines,
            offset=offset,
            max_bytes=max_bytes,
        )
    except SessionLogNotFound:
        raise HTTPException(status_code=404, detail="会话日志不存在或已清理")
    except SessionLogOffsetError:
        raise HTTPException(status_code=400, detail="offset 超出日志范围")
    except OSError:
        log.exception("读取会话日志失败 sid=%s", conversation_id)
        raise HTTPException(status_code=500, detail="读取会话日志失败")

    return Response(
        content=page.content,
        media_type="text/plain; charset=utf-8",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Log-File-Size": str(page.file_size),
            "X-Log-Start-Offset": str(page.start_offset),
            "X-Log-End-Offset": str(page.end_offset),
            "X-Log-Has-Earlier": str(page.has_earlier).lower(),
            "X-Log-Has-More": str(page.has_more).lower(),
        },
    )


@router.get("/{sid}/turns", response_model=TurnListResponse)
async def list_turns(
    sid: uuid.UUID,
    request: Request,
    after_index: int = Query(default=-1, ge=-1),
    limit: int = Query(default=50, ge=1, le=200),
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> TurnListResponse:
    """历史对话轮次，按 ``after_index`` 游标分页。

    已关闭/过期的会话仍可读取（只读历史记录）；按用户隔离
    （其他用户的会话返回 404）。
    """
    await _load_owned(sid, db, user.login_name)
    total = (await db.execute(
        select(func.count())
        .select_from(ConversationTurn)
        .where(ConversationTurn.conversation_id == sid)
    )).scalar_one()
    turns = (await db.execute(
        select(ConversationTurn)
        .where(
            ConversationTurn.conversation_id == sid,
            ConversationTurn.turn_index > after_index,
        )
        .order_by(ConversationTurn.turn_index.asc())
        .limit(limit)
    )).scalars().all()
    # has_artifact 直接读轮次行 artifacts 列（产物内嵌于轮次行，无需二次查询）。
    #
    # 现役产物按 storage_key 判定：被裁剪轮（stub）保留其余元数据（供成果数统计），
    # 但文件已删、不可预览/下载 —— 不作为产物展示，前端轮次切换条仍只显示最新一轮。
    #
    # 历史去重已从源头解决：_turn_since 按轮次时间窗过滤 mtime，未改文件的轮次
    # 不会登记产物（supervisor._turn_since）。因此这里不再按「文件名 + 字节大小」
    # 折叠 —— 该签名无法区分「重新生成了同名同大小文件」与「没改文件」，会把
    # 微调后字节数恰好不变的产物误判为重复（如改 SVG 坐标/箭头方向/色值），
    # 表现为「当时有预览、刷新/重进后消失」。每轮产物直接以 storage_key 为准。
    items: list[TurnResponse] = []
    for t in turns:
        art = t.artifacts or {}
        has_artifact = bool(art.get("storage_key"))
        filename = art.get("filename") if has_artifact else None
        items.append(
            TurnResponse(
                turn_id=t.id,
                turn_index=t.turn_index,
                status=t.status,
                prompt=t.prompt,
                assistant_text=t.assistant_text,
                error_message=t.error_message,
                has_artifact=has_artifact,
                filename=filename,
                saved_at=t.saved_at,
                tool_events=_decode_turn_tool_events(t.tool_events),
                started_at=t.started_at,
                finished_at=t.finished_at,
            )
        )
    return TurnListResponse(items=items, total=total)


@router.post("/{sid}/turns", response_model=TurnResponse)
async def submit_turn_rest(
    sid: uuid.UUID,
    body: TurnSubmitRequest,
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> TurnResponse:
    """非 WS 对话轮次回退。正在处理中的会话返回 409。"""
    await _load_owned(sid, db, user.login_name)
    sup = get_supervisor()
    try:
        live = sup.get(sid)
    except SessionNotFound:
        raise HTTPException(status_code=409, detail="会话未活跃；请通过 WebSocket 重连")
    if live.busy:
        raise HTTPException(status_code=409, detail="当前正在处理对话轮次")
    # 模型切换必须走 WebSocket：REST 通道把 /model 当普通轮次消费 —— 切换本身有
    # 副作用（重写网关配置 / 重建 API 客户端），却不产出 turn_complete / turn_error，
    # 只能落到 502「对话轮次未完成」；同时 WS 侧收不到 model_switched 回执，前端
    # 下拉显示态会与后端实际模型不一致（切换已生效，界面却回滚/卡住）。
    # 用 409 显式拒绝，前端据此提示「等待 WS 连接就绪后重试」并走 WS 通道。
    if _is_model_command(body.text):
        raise HTTPException(status_code=409, detail="模型切换请通过 WebSocket 提交")
    # 注入本轮附件：按上传角色分三路（待改源码 / 现状截图 / 需求文档）。
    text = body.text
    image_paths: list[str] = []
    # 编辑会话必须先有待改页面。校验放在提交处而不是上传处：用户可以先传改造
    # 说明、再传页面，上传阶段逐文件判必然误伤；而「一句话都没附件」的第二轮
    # 也该放行（第一轮传的页面仍是改造对象），所以按目录累计口径判。
    # 斜杠命令已在上面被 409 拦掉；生成会话不解析目录，避免每轮多做一次归位。
    if is_edit_session(live.session_type):
        source_error = edit_source_error(
            await resolve_req_dir_with_heal(live), live.session_type
        )
        if source_error:
            raise HTTPException(status_code=400, detail=source_error)
    if body.files:
        # 目录归位（历史 uuid 目录 → derive 目录）必须在注入前完成，否则
        # 找不到源文件而被静默跳过。
        await resolve_req_dir(live)
        await reconcile_requirement_docs(live)
        # 与 ws.py 共用同一个分流函数，两条通道不能各写一套。
        ctx, image_paths = build_attachment_context(
            Path(live.cwd), body.files,
            session_id=getattr(live, "session_id", None),
        )
        if ctx:
            text = ctx + "\n\n" + text
    # 运行对话轮次直至完成（收集最终帧集合）。
    final_turn = None
    has_artifact = False
    async for frame in sup.stream_turn(
        sid, text, db=db, permission_mode=body.permission_mode,
        user_prompt=body.text, images=image_paths or None,
    ):
        if frame.get("type") == "turn_complete":
            has_artifact = bool(frame.get("has_artifact", False))
            turns = (await db.execute(
                select(ConversationTurn)
                .where(ConversationTurn.conversation_id == sid)
                .order_by(ConversationTurn.turn_index.desc())
                .limit(1)
            )).scalars().first()
            final_turn = turns
            break
        if frame.get("type") == "turn_error":
            raise HTTPException(status_code=502, detail=frame.get("message", "对话轮次错误"))
    if final_turn is None:
        raise HTTPException(status_code=502, detail="对话轮次未完成")
    return TurnResponse(
        turn_id=final_turn.id,
        turn_index=final_turn.turn_index,
        status=final_turn.status,
        prompt=final_turn.prompt,
        assistant_text=final_turn.assistant_text,
        error_message=final_turn.error_message,
        has_artifact=has_artifact,
        filename=(final_turn.artifacts or {}).get("filename"),
        saved_at=final_turn.saved_at,
        started_at=final_turn.started_at,
        finished_at=final_turn.finished_at,
    )


def _evict_oldest_docs(req_dir: Path) -> tuple[int, list[str]]:
    """淘汰会话需求文档目录中超出上限的最旧源文件（连带同名 .md）。

    返回 ``(淘汰后留存总数, 被淘汰文件名列表)``：总数供前端展示「会话内共
    N 个文件」，名单供前端移除对应附件卡（否则输入框继续显示服务端已删除
    的文件，用户会误以为它还在）。

    源文件口径与 ``document_parser.source_files`` 同源（非 .md + 清单内的
    .md 源文档），Agent 解析产物与孤儿 .md 不计数、不参与淘汰。淘汰时同步
    把文件名从上传清单移除，保持「清单 = 当前真实上传集」。

    淘汰顺序：需求文档先出局，源文件后出局（同类内按 mtime 旧→新）。源文件是
    编辑会话的改造基线，常是最早上传的，纯按 mtime 会让后补的说明材料把页面
    挤掉；全目录只剩源文件时仍按旧→新淘汰，保证 5 个上限能收敛。
    """
    req_dir = Path(req_dir)
    if not req_dir.is_dir():
        return 0, []
    # 前置清理孤儿 .md（源文件已被淘汰、且非用户上传的残留产物）：正常路径
    # 已由「淘汰时连带删同名 .md」堵住，这里兜底自愈恢复历史快照带回的残留。
    for p in list(req_dir.iterdir()):
        if p.is_file() and is_orphan_md(req_dir, p):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
    srcs = sorted(source_files(req_dir), key=lambda p: p.stat().st_mtime)
    # 淘汰顺序：先需求文档、后源文件，同类内按 mtime 从旧到新。
    # 源文件是编辑会话的改造基线，而它往往是最早上传的 —— 纯按 mtime 排会让
    # 「后补的说明材料」把页面本身挤掉。全目录只剩源文件时仍按旧→新淘汰，
    # 否则 5 个上限在纯截图场景下永远收敛不了。
    roles = read_upload_roles(req_dir)
    order = sorted(
        srcs,
        key=lambda p: (roles.get(p.name) == ROLE_SOURCE, p.stat().st_mtime),
    )
    evicted: list[str] = []
    while len(srcs) > MAX_REQ_DOCS:
        oldest = order.pop(0)
        srcs.remove(oldest)
        try:
            oldest.unlink(missing_ok=True)
            # 同名 .md 一起删：它是该源文件的解析产物，源文件没了就是孤儿，
            # 留着既占空间又会在回传时被误认为有效解析结果。用户自己上传的
            # .md（清单记录）不能被当作别人的解析产物删掉。
            companion = req_dir / (oldest.stem + ".md")
            if companion != oldest and companion.is_file() and not is_uploaded_doc(req_dir, companion):
                companion.unlink(missing_ok=True)
            evicted.append(oldest.name)
        except OSError:
            pass
    if evicted:
        uploaded = read_uploaded_manifest(req_dir)
        uploaded.difference_update(evicted)
        write_uploaded_manifest(req_dir, uploaded)
    return len(srcs), evicted


# 同一会话的上传/删除必须串行：写盘 → 淘汰 → 镜像（以及清单的读改写）共享
# 同一份目录状态，并发（多标签页 / 批量选择触发的多个请求）时谁先谁后不
# 确定，会出现「刚上传的文件被另一请求淘汰」、清单丢条目或最终数量抖动。
_upload_locks: dict[str, asyncio.Lock] = {}


def _upload_lock(sid: uuid.UUID) -> asyncio.Lock:
    """取会话级上传锁（进程内）。锁对象常驻，随会话数量增长而线性增加，
    单个 Lock 开销极小，不做回收以免回收瞬间产生两把并行锁。"""
    key = str(sid)
    lock = _upload_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _upload_locks[key] = lock
    return lock


def _safe_upload_name(name: str) -> str:
    """清洗需求文档上传文件名：仅保留 basename、过滤危险字符、保留中文。"""
    base = Path(name).name.strip()
    base = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", base)
    return base[:200] or "document"


def _record_upload(req_dir: Path, filename: str, role: str = ROLE_REQUIREMENT) -> None:
    """把新上传的文件名（及其角色）写入用户上传清单（_uploaded.json）。

    只有 source 角色才落 roles 项：requirement 是默认语义，不写进去可以让
    普通上传会话的清单与引入角色前保持同构；同名覆盖上传时按新角色改写。
    """
    uploaded = read_uploaded_manifest(req_dir)
    uploaded.add(filename)
    roles = read_upload_roles(req_dir)
    if role == ROLE_SOURCE:
        roles[filename] = ROLE_SOURCE
    else:
        roles.pop(filename, None)
    write_uploaded_manifest(req_dir, uploaded, roles)


def _record_delete(req_dir: Path, filename: str) -> None:
    """从用户上传清单移除被删除的文件名。"""
    uploaded = read_uploaded_manifest(req_dir)
    uploaded.discard(filename)
    write_uploaded_manifest(req_dir, uploaded)


@router.post("/{sid}/files", response_model=UploadDocResponse)
async def upload_doc(
    sid: uuid.UUID,
    file: UploadFile = File(...),
    role: str = Form(
        ROLE_REQUIREMENT,
        description=(
            "上传角色：requirement=需求说明文档（默认，会被 read-document 解析）；"
            "source=待编辑页面本身（html / mhtml / png / jpg，原样交给 Agent 改）。"
            "编辑会话允许两类混传，但至少要有一个 source（提交轮次时校验）"
        ),
    ),
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> UploadDocResponse:
    """上传需求说明文档或待编辑源文件，仅保存源文件本身。

    两类文件都落在会话工作区**之外**的 module 级用户资料目录
    ``{workspace_root}/{module}/requirement-docs/{sid}/``（与 Agent 项目产物
    目录完全隔离，Agent 清空工作区不会误删），并把「角色」记进
    ``_uploaded.json``：

    - ``role=requirement``（默认）：需求文档，由会话内 Agent 调用
      read-document 解析成同名 .md，提交轮次时注入解析内容 + 解析提示。
    - ``role=source``：待编辑页面（html / mhtml / 截图），不解析、不改写，
      提交轮次时注入「原文件绝对路径 + 复制到工作区改副本」的指令。

    编辑会话的两类附件可以混传（页面 + 改造需求说明），由前端按扩展名逐文件
    定角色；「至少要有一个 source」不在这里判，放到提交轮次（用户可以先传文档
    再传页面，上传阶段逐文件判必然误伤）。

    角色只写清单、不建子目录：``source_files()`` / ``collect_all_tar()`` 都是
    只扫第一层的，另开子目录会让源文件被判定为「目录内没有源文件」而整目录
    不镜像到容器。
    """
    conv = await _load_owned(sid, db, user.login_name)
    sup = get_supervisor()
    try:
        live = sup.get(sid)
    except SessionNotFound:
        raise HTTPException(status_code=409, detail="会话未活跃；请刷新页面后重试")
    if live.busy:
        raise HTTPException(status_code=409, detail="当前正在处理对话轮次，请稍后重试")

    if role not in UPLOAD_ROLES:
        raise HTTPException(
            status_code=400,
            detail=f"未知的上传角色：{role}；只支持 {' / '.join(UPLOAD_ROLES)}",
        )

    # source 的语义是「改造已有页面」，只对编辑会话成立。
    if role == ROLE_SOURCE:
        err = source_role_error(conv.session_type)
        if err:
            raise HTTPException(status_code=400, detail=err)

    filename = _safe_upload_name(file.filename or "document")
    ext = Path(filename).suffix.lower()
    if role == ROLE_SOURCE:
        # 源文件白名单独立于需求文档白名单：.html 两边都有但语义相反，
        # .mhtml / .mht（浏览器单文件网页）只在这里有意义 —— 需求文档侧
        # 读不了归档，编辑侧要先转成可编辑的 HTML。
        if not is_supported_source(filename):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"不支持的文件类型：{ext or '(无扩展名)'}；"
                    "待编辑页面支持 html / mhtml / png / jpg / jpeg"
                ),
            )
    # 图片对所有主模型放行：多模态模型直接看图，其余由平台 .env 的 VISION_*
    # 模型转成文字。图片解析是平台级能力，不在上传入口按模型裁剪。
    elif not (is_supported(filename) or is_supported_image(filename)):
        raise HTTPException(
            status_code=400,
            detail=(
                f"不支持的文件类型：{ext or '(无扩展名)'}；"
                "支持 pdf / docx / pptx / html / md / txt 与 jpg / png / webp / gif"
            ),
        )
    # 图片单独一档上限：它不走 read-document，而是 base64 直接进模型请求体，
    # 且随历史每轮重发。文档 10MB 只占磁盘，图片 10MB 会让几轮之后必然超限。
    limit = MAX_IMAGE_UPLOAD_SIZE if is_supported_image(filename) else MAX_UPLOAD_SIZE
    data = await file.read(limit + 1)
    if len(data) > limit:
        # 上限数字从常量推导，避免文案与常量漂移。
        mb = limit // (1024 * 1024)
        detail = (
            f"图片过大（上限 {mb}MB）；请压缩后重传，或改用截图工具降低分辨率"
            if limit == MAX_IMAGE_UPLOAD_SIZE
            else f"文件过大（上限 {mb}MB）"
        )
        raise HTTPException(status_code=413, detail=detail)

    # 单文件网页（.mhtml / .mht）在入口处转成自包含 HTML：归档是 MIME 分段，
    # 模型读不出页面结构、预览也只能显示一段 base64，转换一次之后下游
    # （轮次注入、产物定位、预览、下载）全部只认 .html，不必再开分支。
    # 文件名随之改成 .html：用户再传同名归档就是覆盖，会话里不会堆出两份基线。
    converted_from = ""
    if role == ROLE_SOURCE and ext in MHTML_EXTS:
        try:
            html = await run_in_threadpool(convert_mhtml, data)
        except MhtmlError as exc:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"「{filename}」无法解析为网页：{exc}。"
                    "请用浏览器「另存为 → 网页，单个文件」重新保存，"
                    "或改传 HTML / 页面截图。"
                ),
            )
        converted_from = filename
        filename = Path(filename).stem + ".html"
        data = html.encode("utf-8")

    # 写盘 → 记录清单 → 淘汰 → 镜像整体串行：并发上传时这几步必须基于同一份
    # 目录状态，否则会出现「A 刚写入被 B 的淘汰删掉」、清单丢条目或数量抖动。
    # 目录解析（含历史 uuid 目录归位）也放在锁内，避免两个上传同时迁移。
    async with _upload_lock(sid):
        req_dir = await resolve_req_dir(live)
        await run_in_threadpool(req_dir.mkdir, parents=True, exist_ok=True)
        # 一轮只登记一个产物，所以一个编辑会话只接受一个待改页面源码。
        # 第二个页面在这里就拦下，不留到提交时才失败。
        if role == ROLE_SOURCE:
            err = page_source_conflict(req_dir, filename)
            if err:
                raise HTTPException(status_code=400, detail=err)
        src = req_dir / filename
        # 同名覆盖：先清理旧的解析产物，避免 Agent 读到过期内容。用户自己
        # 上传的 .md（清单记录）是源文件，不能当作别人的解析产物删掉。
        companion = req_dir / (Path(filename).stem + ".md")
        if companion != src and not is_uploaded_doc(req_dir, companion):
            companion.unlink(missing_ok=True)
        await run_in_threadpool(src.write_bytes, data)
        # 记录用户上传清单：显式标记「该文件名是用户上传的源文件」，供后续
        # 区分「用户上传的 .md」与「Agent 解析产物 / 孤儿 .md」。
        await run_in_threadpool(_record_upload, req_dir, filename, role)
        # 落盘后统计同一会话目录内累计源文件数，超出上限淘汰最旧（连带同名
        # .md）。同一 sid 的目录跨多轮对话、分批上传持续累积，此处是唯一
        # 收敛点；返回留存总数（前端提示「共 N 个」）与被淘汰名单（前端移除
        # 对应附件卡）。
        total, evicted = await run_in_threadpool(_evict_oldest_docs, req_dir)

        # 整体镜像到容器私有副本（先清空再解压），保证容器内源文件数量与 .md
        # 与 backend 完全一致；不再依赖提交轮次时才同步。同步与否由 reconcile
        # 自己判定：会话未绑定槽位时它返回 False（文件只落在 backend，下一轮
        # 提交前收敛），前端据此提示「将在下一轮对话同步」，不谎报已生效。
        try:
            synced = await reconcile_requirement_docs(live)
        except Exception as exc:
            synced = False
            log.warning("上传后镜像需求文档到容器失败（容错，提交时重试）：%s", exc)

    return UploadDocResponse(
        filename=filename,
        path=f"{REQ_DIR_NAME}/{filename}",
        size=len(data),
        # Agent 解析后的预期产物路径（与源文件同目录、同名 .md）；
        # 源文件不做解析，没有对应 .md，返回空串而不是一个不存在的路径。
        markdown_path=(
            "" if role == ROLE_SOURCE
            else f"{REQ_DIR_NAME}/{Path(filename).stem}.md"
        ),
        role=role,
        message=(
            (
                f"上传成功，已将单文件网页「{converted_from}」转为「{filename}」"
                "（样式与图片已内联），Agent 将在此基础上改造现有页面"
                if converted_from
                else "上传成功，Agent 将在此基础上改造现有页面"
            )
            if role == ROLE_SOURCE
            else "上传成功，Agent 将在对话中解析该文件"
        ),
        total=total,
        evicted=evicted,
        synced=synced,
    )


@router.delete("/{sid}/files")
async def delete_doc(
    sid: uuid.UUID,
    filename: str = Query(..., min_length=1, max_length=255),
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    """删除已上传的需求说明文档（源文件与解析出的 markdown 一并清理）。"""
    await _load_owned(sid, db, user.login_name)
    sup = get_supervisor()
    try:
        live = sup.get(sid)
    except SessionNotFound:
        raise HTTPException(status_code=409, detail="会话未活跃；请刷新页面后重试")

    safe = _safe_upload_name(filename)
    async with _upload_lock(sid):
        # 目录归位后再删：历史遗留写在 uuid 目录里的文件也是用户能看到的附件，
        # 归位后删除才对得上「删掉的那个」。
        req_dir = (await resolve_req_dir(live)).resolve()
        candidates = [
            req_dir / safe,
            req_dir / (Path(safe).stem + ".md"),
        ]
        removed = False
        for p in candidates:
            try:
                if p.exists() and p.resolve().is_relative_to(req_dir):
                    p.unlink()
                    removed = True
            except OSError:
                pass
        if not removed:
            raise HTTPException(status_code=404, detail="文件未找到")
        # 同步从用户上传清单移除被删文件名，保持清单与实际一致（否则同名
        # 重新上传前，清单里残留的名字会让 .md 被误判为源文件）。
        await run_in_threadpool(_record_delete, req_dir, safe)
        # 删除后立即镜像：否则容器继续持有已删除的文件（漏删的源文件会
        # 被 Agent 当作用户资料读取），要等到下一轮提交才收敛。轮次执行中
        # 不动容器，避免 Agent 读目录时文件被替换。
        if not live.busy:
            try:
                # allow_empty：删光最后一个文件时也要把容器清空，不能因为
                # 「backend 目录为空」就跳过镜像留下旧文件。
                await reconcile_requirement_docs(live, allow_empty=True)
            except Exception as exc:
                log.warning("删除后镜像需求文档到容器失败（容错，提交时重试）：%s", exc)
    return {"deleted": True, "filename": safe}


async def _iterfile(fileobj, start: int = 0, length: int | None = None, chunk: int = 1024 * 1024) -> AsyncGenerator[bytes, None]:
    try:
        # 跳过起始偏移：S3 的 StreamingBody 不支持 seek，若直接调用
        # fileobj.seek(start) 会抛 AttributeError/UnsupportedOperation，使
        # StreamingResponse 的生成器在发出首帧前就异常 —— 此时
        # Content-Length 响应头已写入，但实际 body 为空，触发
        # "响应体长度与 Content-Length 不匹配"。统一用「读取并丢弃」实现跳过，
        # 对本地文件句柄与 S3 流式体均兼容。
        skip = start
        while skip > 0:
            drop = await run_in_threadpool(fileobj.read, min(chunk, skip))
            if not drop:
                break
            skip -= len(drop)
        remaining = length
        while remaining is None or remaining > 0:
            read_size = min(chunk, remaining) if remaining is not None else chunk
            data = await run_in_threadpool(fileobj.read, read_size)
            if not data:
                break
            if remaining is not None:
                remaining -= len(data)
            yield data
    except Exception as exc:
        # 兜底：流式发送中任何异常不要向上抛出，否则 Starlette 已写出
        # Content-Length 头却无法补齐 body，客户端报体长度不匹配。
        log.warning("流式下载中断（已截断响应）: %s", exc)
        return
    finally:
        try:
            fileobj.close()
        except Exception:  # noqa: BLE001
            pass


@router.get("/{sid}/turns/{idx}/artifact")
async def download_artifact(
    sid: uuid.UUID,
    idx: int,
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
):
    """下载对话轮次产物，支持 HTTP Range（镜像 service/）。"""
    await _load_owned(sid, db, user.login_name)
    turn = (await db.execute(
        select(ConversationTurn).where(
            ConversationTurn.conversation_id == sid,
            ConversationTurn.turn_index == idx,
        ).limit(1)
    )).scalars().first()
    # 产物元数据内嵌于轮次行（artifacts 列）。storage_key 为空 = 本轮无产物
    # 或已被裁剪（裁剪保留其余元数据、仅清 storage_key，供成果数统计）。
    art = turn.artifacts if turn is not None else None
    if not art or not art.get("storage_key"):
        raise HTTPException(status_code=404, detail="产物未找到")

    return stream_artifact_response(
        request,
        storage_for_kind(art.get("storage_kind") or "local"),
        art["storage_key"],
        art.get("filename"),
        default_name=f"{sid}_{idx}.mp4",
    )


def stream_artifact_response(
    request: Request,
    storage,
    key: str,
    filename: str | None,
    *,
    default_name: str,
):
    """产物流式响应（source / stream / Range / 下载）—— 会话产物与收藏产物共用。

    Content-Type 按扩展名推断；Range 交给存储后端原生切片（S3 StreamingBody
    不支持 seek，切片结果直接透传，Content-Range / Content-Length 取自存储层
    返回值）；stream 模式 inline 供 iframe/video/img 内嵌渲染，其余 attachment。
    """
    # 源码查看（mode=source）：html 类产物以文本返回，供预览面板「源码」
    # tab 展示；二进制产物（mp4 等）返回 415。
    if request.query_params.get("mode") == "source":
        try:
            fileobj, _ = storage.open(key)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="产物文件未找到")
        try:
            data = fileobj.read()
        finally:
            fileobj.close()
        if b"\x00" in data:
            raise HTTPException(status_code=415, detail="产物为二进制，不支持源码查看")
        return Response(
            content=data.decode("utf-8", errors="replace"),
            media_type="text/plain; charset=utf-8",
        )

    # 下载/流式均由本服务同源返回：预签名 302 跳转到 MinIO 内网域名
    # （minio:9000）浏览器无法解析，且跨域后 <a download> 失效会变成
    # 页面跳转 —— 移除该路径，统一走下方流式（attachment + Range）。

    range_header = request.headers.get("Range")
    is_range = bool(range_header) and range_header.startswith("bytes=")
    # Content-Type 按扩展名推断：html/svg/png 等非视频产物用 stream 模式
    # 返回时若仍写 video/mp4，HtmlPreview/图片预览会拿到错误 MIME 而失败。
    content_type = _artifact_content_type(filename)
    # Content-Disposition：stream 模式供 <iframe>/<video>/<img> 内嵌渲染，
    # 必须用 inline —— attachment 会让浏览器改为触发下载、iframe 区域
    # 保持空白（预览失效根因之一）；其余模式（直链下载）保持 attachment，
    # 中文等非 ASCII 文件名经 _attachment_disposition 走 RFC 5987 编码。
    mode = request.query_params.get("mode")
    disposition = (
        "inline"
        if mode == "stream"
        else _attachment_disposition(filename or default_name)
    )

    if is_range:
        # Range 请求：交给存储后端原生切片（S3 走 get_object(Range=...)、
        # 本地走 file.seek）。关键 —— 绝不能对返回的流再调用 seek：S3 的
        # StreamingBody 不支持 seek，手动 seek 会抛异常使 StreamingResponse
        # 已写出 Content-Length 头却 body 为空，触发「响应体长度与
        # Content-Length 不匹配」，视频无法播放。切片结果直接透传，
        # Content-Range / Content-Length 取自存储层返回值，保证一致。
        spec = range_header[len("bytes="):].strip()
        # 先取总大小用于规整 Range 参数（避免非法区间）。探测流只读大小，
        # 用毕立即关闭 —— 否则 local 泄漏文件句柄、S3 泄漏 StreamingBody
        # 连接（每次 Range 请求漏一个连接，视频拖拽播放会逐渐耗尽连接池）。
        try:
            probe, total = storage.open(key)
            try:
                probe.close()
            except Exception:  # noqa: BLE001
                pass
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="产物文件未找到")
        if not total:
            raise HTTPException(status_code=404, detail="产物文件为空")
        start = 0
        end = total - 1
        try:
            start_str, _, end_str = spec.partition("-")
            if not start_str:
                suffix = int(end_str)
                start = max(0, total - suffix)
                end = total - 1
            else:
                start = int(start_str)
                end = min(int(end_str), total - 1) if end_str else total - 1
        except (ValueError, IndexError):
            start, end = 0, total - 1
        start = max(0, min(start, end))
        end = min(max(start, end), total - 1)
        try:
            fileobj, total, content_range, sent = storage.open_range(key, start, end)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="产物文件未找到")
        headers = {
            "Content-Type": content_type,
            "Content-Disposition": disposition,
            "Accept-Ranges": "bytes",
            "Content-Range": content_range,
            "Content-Length": str(sent),
        }
        return StreamingResponse(
            _iterfile(fileobj, start=0, length=sent),
            status_code=206,
            media_type=content_type,
            headers=headers,
        )

    # 全量下载/流式（无 Range）：按原逻辑打开并整段推送。
    try:
        fileobj, size = storage.open(key)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="产物文件未找到")
    headers = {
        "Content-Type": content_type,
        "Content-Disposition": disposition,
        "Accept-Ranges": "bytes",
        "Content-Length": str(size),
    }
    return StreamingResponse(
        _iterfile(fileobj, start=0, length=size),
        status_code=200,
        media_type=content_type,
        headers=headers,
    )


# ── 会话激活 / 停用（预暖池）─────────────────────────────────────────


@router.post("/{sid}/activate", response_model=SessionResponse)
async def activate_session(
    sid: uuid.UUID,
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> SessionResponse:
    """激活 COLD 会话：从 MinIO 加载工作空间并分配预暖池容器。

    在预暖池模式下，此操作通过从 MinIO 加载数据到可用容器来恢复
    之前停用的会话。process/container 模式下降级为普通 rehydrate。

    返回更新后的会话元数据，含 WS 连接 URL。
    """
    conv = await _load_owned(sid, db, user.login_name)
    sup = get_supervisor()

    if sup.has(sid):
        return _to_response(conv, request)

    if conv.status != SessionStatus.COLD:
        raise HTTPException(
            status_code=409,
            detail=f"无法激活{_SESSION_STATUS_ZH.get(conv.status, conv.status.value)}的会话，请刷新页面后重试",
        )

    try:
        # supervisor 内无存活实例（停用 / 网关重启后）时，用 DB 行
        # 重新武装（re-arm）live 会话：注册 + 快照恢复决策 + spawn
        # （内部 resolve_for_conversation 会匹配刚注册的 live → RESUME）。
        # 旧实现误用 rehydrate —— 它要求 live 仍注册在 supervisor 内，
        # 此处 sup.get() 必然抛 SessionNotFound → 永远 404。
        await sup.create_session_from_existing(conv, user.login_name, db=db)
        conv = await db.get(Conversation, sid)
        if conv is None:
            raise HTTPException(status_code=404, detail="activate 后会话未找到")
        return _to_response(conv, request)
    except CapacityFullError:
        raise HTTPException(status_code=503, detail="池内无可用容器")
    except BackendProcessError as exc:
        # 与 create 路径一致：后端启动失败暴露 503 + 业务错误码。
        raise HTTPException(
            status_code=503,
            detail={"code": "backend_start_failed", "message": str(exc)},
        )
    except SessionNotFound:
        raise HTTPException(status_code=404, detail="会话未找到")


@router.post("/{sid}/deactivate")
async def deactivate_session(
    sid: uuid.UUID,
    request: Request,
    force: bool = Query(
        default=False,
        description="强制停用：即使该会话此刻正有轮次在生成也先中断再停用（仅用于用户显式中断本页自己的会话）",
    ),
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    """停用 LIVE 会话：保存工作空间到 MinIO 并释放容器。

    会话数据持久保存在 MinIO 中以供后续重新激活。容器归还至预暖池，
    等待下一个会话使用。状态收敛为 COLD（可恢复），区别于 DELETE 的
    CLOSED 终结态。

    并发保护：非 ``force`` 时，若该会话此刻正有轮次在生成（可能由同一用户的
    另一标签页驱动）则拒绝 409，绝不静默打断 —— 用户主动中断自己会话走
    WS interrupt，或经确认弹窗后带 ``force=true`` 重试。
    """
    conv = await _load_owned(sid, db, user.login_name)
    sup = get_supervisor()

    if not sup.has(sid):
        raise HTTPException(status_code=409, detail="会话未活跃")

    # 生成中守卫：非强制时不打断正在生成的轮次（跨标签页保护）。
    if not force and sup.is_busy(sid):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "session_generating",
                "message": "该会话正在生成中，无法中断",
            },
        )

    try:
        await sup.deactivate(sid)
    except SessionNotFound:
        raise HTTPException(status_code=404, detail="会话未找到")

    # 容器内存档只含产物 + metadata.json（无对话轮次）；此处补写
    # turns.json + 元数据，使 MinIO 存档与 SessionStore 格式一致
    # （minio-history / 恢复路径可读轮次）。sid 用 derive session_id
    # （与容器侧存档 key 一致，H4）。
    try:
        from app.store.session import SessionStore

        turn_rows = (await db.execute(
            select(ConversationTurn)
            .where(ConversationTurn.conversation_id == sid)
            .order_by(ConversationTurn.turn_index.asc())
        )).scalars().all()
        store = SessionStore()
        await store.save_session(
            login_name=conv.login_name,
            sid=conv.session_id or str(conv.id),
            session_type=(
                conv.session_type.value
                if hasattr(conv.session_type, "value")
                else str(conv.session_type)
            ),
            turns=[
                {
                    "turn_index": t.turn_index,
                    "prompt": t.prompt,
                    "assistant_text": t.assistant_text,
                    "status": t.status.value if hasattr(t.status, "value") else str(t.status),
                    "started_at": t.started_at.isoformat() if t.started_at else None,
                    "finished_at": t.finished_at.isoformat() if t.finished_at else None,
                }
                for t in turn_rows
            ],
        )
    except Exception:  # noqa: BLE001 - 存档补写失败不应阻断停用
        log.warning("停用会话 %s 补写 turns.json 失败", sid)

    return {"session_id": str(sid), "status": "deactivated"}


# ── MinIO 会话历史 ──────────────────────────────────────────────────


@router.get("/{sid}/minio-history")
async def get_session_minio_history(
    sid: uuid.UUID,
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    """从 MinIO 获取会话归档信息（元数据 + 对话轮次可用性）。

    前端用于在激活前显示会话预览。
    """
    conv = await _load_owned(sid, db, user.login_name)

    try:
        from app.store.session import SessionStore

        store = SessionStore()
        # 存档 key 以 derive session_id 为准：容器侧 OH_SESSION_ID /
        # MinIO 存档与 create 路径统一，uuid 路由 id 读不到存档。
        archive_sid = conv.session_id or str(conv.id)
        meta, turns, ws_restored = await store.load_session(
            login_name=conv.login_name, sid=archive_sid,
            session_type=conv.session_type.value if conv.session_type else None,
        )
        return {
            "session_id": str(sid),
            "session_type": conv.session_type,
            "created_at": conv.created_at.isoformat() if conv.created_at else None,
            "status": conv.status.value if conv.status else "unknown",
            "turn_count_db": conv.turn_count,
            "minio_archive": {
                "available": meta is not None,
                "archived_at": meta.get("archived_at") if meta else None,
                "turn_count_archive": meta.get("turn_count", 0) if meta else 0,
                "workspace_restored": ws_restored,
                "session_type": meta.get("session_type") if meta else None,
            } if meta else {"available": False},
        }
    except RuntimeError:
        return {
            "session_id": str(sid),
            "session_type": conv.session_type,
            "minio_archive": {"available": False, "error": "MinIO 未配置"},
        }


@router.get("/minio-sessions")
async def list_minio_sessions(
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
) -> list[dict[str, object]]:
    """直接从 MinIO 列出当前用户的所有已归档会话。

    绕过数据库——前端用于发现已归档但未记录在本地 DB 的会话。
    """
    try:
        from app.store.session import SessionStore

        store = SessionStore()
        # login_name 由依赖强制非空（缺失 401），直接按此维度列出。
        return await store.list_sessions(user.login_name)
    except RuntimeError:
        return []
