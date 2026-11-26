"""个人空间：作品收藏（收藏制）与任务统计。

数据模型（收藏已并入轮次行，无独立收藏表）：
- 完成数 = 用户（未软删）会话里 ``ConversationTurn.artifacts`` 非空的轮次数
  （产物元数据内嵌于轮次行，一轮一产物）。
- 收藏数 = ``ConversationTurn.saved_at`` 非空的轮次数。
- 收藏采用「引用 + 转存」：收藏时把物理文件从原 ``storage_key`` 深拷贝到
  独立的 ``artifact/{sid}/{turn_index}/...`` 路径（路径由轮次派生，无需
  单独存储），原会话软删清 MinIO / 产物裁剪时不影响已收藏作品 —— 若产物
  本身被裁剪，收藏随产物一并失效（见 supervisor._prune_artifact_turns）。
- 收藏者恒为会话所有者（按 login_name 隔离），无独立收藏者维度。
"""

from __future__ import annotations

import asyncio
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.artifacts import saved_copy_key
from app.db import get_db
from app.deps import GuipUserInfo, get_guip_user_info
from app.db.models import (
    artifact_kind_from_session_type,
    Conversation,
    ConversationTurn,
    SessionType,
)
from app.routers.sessions import stream_artifact_response
from app.schemas import (
    ArtifactCountsResponse,
    SavedArtifactListResponse,
    SavedArtifactResponse,
    SiteStatsResponse,
    SkillStatsItem,
    UserStatsItem,
    UserStatsResponse,
)
from app.storage.s3 import S3ArtifactStorage, storage_for_saved
from app.stats.queries import has_artifact_clause

router = APIRouter(prefix="/v1", tags=["saved-artifacts"])

log = logging.getLogger(__name__)

# 每用户收藏串行锁（见 save_artifact 说明）。字典随用户数增长，内网规模可忽略。
_save_locks: dict[str, asyncio.Lock] = {}


def _require_admin(user: GuipUserInfo) -> None:
    """全站统计的管理员门槛：白名单为空则一律拒绝（默认安全）。

    ``/stats/all`` 返回全站 login_name / 姓名 / 作品数，属管理视角数据，
    因此只对 ``settings.admin_login_names`` 中的登录名开放。
    """
    allowed = {n.strip() for n in settings.admin_login_names.split(",") if n.strip()}
    if user.login_name not in allowed:
        raise HTTPException(status_code=403, detail="需要管理员权限")

# kind（作品大类）→ 会话技能类型（反查，用于列表按 kind 过滤）。
# 从 artifact_kind_from_session_type 派生，不再手写第二张表：两处各维护一份时，
# 正向加了新类型而反查忘补，表现就是「作品在个人空间可见，按大类筛选却查不到」。
# kind=other 不建反查项（前端没有这个筛选项）。
_KIND_TO_SESSION_TYPES: dict[str, set[str]] = {}
for _st in SessionType:
    _kind = artifact_kind_from_session_type(_st)
    if _kind != "other":
        _KIND_TO_SESSION_TYPES.setdefault(_kind, set()).add(_st.value)


async def _load_turn_and_own(
    sid: uuid.UUID, turn_index: int, user: GuipUserInfo, db: AsyncSession
) -> tuple[ConversationTurn, Conversation]:
    """加载轮次并校验归属（按会话 login_name）。

    身份头由依赖强制非空（缺失 401），login_name 由前端统一获取。
    """
    conv = await db.get(Conversation, sid)
    if conv is None or conv.login_name != user.login_name:
        raise HTTPException(status_code=404, detail="会话未找到")
    turn = (
        await db.execute(
            select(ConversationTurn).where(
                ConversationTurn.conversation_id == sid,
                ConversationTurn.turn_index == turn_index,
            )
        )
    ).scalars().first()
    if turn is None:
        raise HTTPException(status_code=404, detail="轮次未找到")
    return turn, conv


@router.post(
    "/sessions/{sid}/turns/{turn_index}/artifact/save",
    response_model=SavedArtifactResponse,
    status_code=201,
)
async def save_artifact(
    sid: uuid.UUID,
    turn_index: int,
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> SavedArtifactResponse:
    """收藏某轮产物到个人空间（幂等：重复收藏返回现状）。

    产物元数据取自轮次行 ``artifacts`` 列；物理文件从会话存储跨桶深拷贝到
    **收藏专用桶**（``storage_for_saved``，不设 ILM —— 长期保存，独立于
    会话桶的一月一清），对象键写入 ``saved_storage_key``，预览/下载走
    收藏桶路径。每用户收藏数量有上限（``saved_artifacts_limit``，默认 50），
    超出后需先取消收藏才能收藏新产物。

    「数量上限检查 → 跨桶转存 → 落库」不是原子操作，DB 侧也没有对应的数量
    约束，多标签页并发收藏会同时通过检查而越界。单进程内用每用户锁串行化
    （覆盖现实场景）；多副本部署仍需 DB 层约束兜底。
    """
    async with _save_locks.setdefault(user.login_name, asyncio.Lock()):
        return await _save_artifact_locked(sid, turn_index, user, db)


async def _save_artifact_locked(
    sid: uuid.UUID,
    turn_index: int,
    user: GuipUserInfo,
    db: AsyncSession,
) -> SavedArtifactResponse:
    """``save_artifact`` 的实际实现（调用方已持有该用户的收藏锁）。"""
    turn, conv = await _load_turn_and_own(sid, turn_index, user, db)
    if turn.saved_at is not None:
        return _to_response(turn, conv)

    art = turn.artifacts or {}
    src_key = art.get("storage_key")
    if not src_key:
        # 产物已被裁剪（retain_artifact_turns）或本轮从未产出产物。
        raise HTTPException(status_code=404, detail="产物不存在或已被清理")

    # 收藏数量上限：超出后必须先清理收藏才能收藏新产物。
    saved_count = (
        await db.execute(
            select(func.count())
            .select_from(ConversationTurn)
            .join(Conversation, ConversationTurn.conversation_id == Conversation.id)
            .where(Conversation.login_name == user.login_name)
            .where(ConversationTurn.saved_at.is_not(None))
        )
    ).scalar_one()
    if saved_count >= settings.saved_artifacts_limit:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "saved_artifacts_limit_exceeded",
                "message": f"收藏数量已达上限（{settings.saved_artifacts_limit}），请先清理部分收藏",
            },
        )

    dst_key = saved_copy_key(sid, turn_index, art.get("filename"))
    saved_storage = storage_for_saved()
    try:
        if isinstance(saved_storage, S3ArtifactStorage):
            # 跨桶转存：源桶为会话产物桶（s3 模式时）；收藏桶独立于 ILM。
            src_bucket = settings.s3_bucket if art.get("storage_kind") == "s3" else None
            saved_storage.copy(src_key, dst_key, src_bucket=src_bucket)
        else:
            # local 模式：同根不同前缀，直接文件复制。
            saved_storage.copy(src_key, dst_key)
    except Exception as exc:  # 复制失败不应残留半条收藏状态
        # 面向用户只给中文通用文案；底层英文异常（S3 ClientError / OSError）仅进日志
        log.exception("收藏转存失败 (sid=%s, turn=%s)", sid, turn_index)
        raise HTTPException(status_code=502, detail="收藏转存失败，请稍后重试")

    turn.saved_at = func.now()
    turn.saved_storage_key = dst_key
    try:
        await db.commit()
        await db.refresh(turn)
    except Exception as exc:
        # commit 失败：收藏标记未落库，但对象已复制成功 —— 删除副本，否则留下
        # 无人引用的孤儿文件（saved_storage_key 未落库，unsave 也无法清理）。
        await db.rollback()
        try:
            saved_storage.delete(dst_key)
        except Exception:
            log.warning("清理收藏副本失败 (key=%s)", dst_key, exc_info=True)
        # 面向用户只给中文通用文案；底层英文异常（SQLAlchemy）仅进日志
        log.exception("收藏保存失败 (sid=%s, turn=%s)", sid, turn_index)
        raise HTTPException(status_code=500, detail="收藏保存失败，请稍后重试") from exc
    return _to_response(turn, conv)


@router.delete("/sessions/{sid}/turns/{turn_index}/artifact/save")
async def unsave_artifact(
    sid: uuid.UUID,
    turn_index: int,
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """取消收藏：清标记 + 删收藏桶内的副本文件（幂等）。"""
    turn, _conv = await _load_turn_and_own(sid, turn_index, user, db)
    if turn.saved_at is None:
        return {"deleted": False}  # 幂等：本就没有收藏
    if turn.saved_storage_key:
        try:
            storage_for_saved().delete(turn.saved_storage_key)
        except Exception:
            pass  # 文件已失联不应阻止取消收藏
    turn.saved_at = None
    turn.saved_storage_key = None
    await db.commit()
    return {"deleted": True}


@router.get("/sessions/{sid}/turns/{turn_index}/artifact/saved")
async def download_saved_artifact(
    sid: uuid.UUID,
    turn_index: int,
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
):
    """收藏产物的预览 / 下载（独立于会话产物接口）。

    数据源为**收藏桶**副本（``saved_storage_key``）—— 会话删除、产物裁剪、
    会话桶 ILM 过期后仍可用。支持 Range（视频拖拽播放）与 mode=source/stream。
    """
    turn, _conv = await _load_turn_and_own(sid, turn_index, user, db)
    if turn.saved_at is None or not turn.saved_storage_key:
        raise HTTPException(status_code=404, detail="收藏不存在")
    art = turn.artifacts or {}
    return stream_artifact_response(
        request,
        storage_for_saved(),
        turn.saved_storage_key,
        art.get("filename"),
        default_name=f"{sid}_{turn_index}.bin",
    )


@router.get("/users/me/saved-artifacts", response_model=SavedArtifactListResponse)
async def list_saved_artifacts(
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    kind: str | None = Query(default=None),
) -> SavedArtifactListResponse:
    """当前用户个人空间列表（分页，可按 kind 过滤）。

    数据源为已收藏的轮次行（收藏者=会话所有者）。会话软删不隐藏收藏
    （作品文件已深拷贝独立存活），故 join 会话仅做归属过滤、不过滤 deleted。
    """
    where = [
        Conversation.login_name == user.login_name,
        ConversationTurn.saved_at.is_not(None),
    ]
    if kind:
        stypes = _KIND_TO_SESSION_TYPES.get(kind)
        if stypes is None:
            return SavedArtifactListResponse(items=[], total=0, limit=limit, offset=offset)
        where.append(Conversation.session_type.in_(list(stypes)))  # type: ignore[attr-defined]
    total = (
        await db.execute(
            select(func.count())
            .select_from(ConversationTurn)
            .join(Conversation, ConversationTurn.conversation_id == Conversation.id)
            .where(*where)
        )
    ).scalar_one()
    rows = (
        await db.execute(
            select(ConversationTurn, Conversation)
            .join(Conversation, ConversationTurn.conversation_id == Conversation.id)
            .where(*where)
            .order_by(ConversationTurn.saved_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return SavedArtifactListResponse(
        items=[_to_response(t, c) for t, c in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/users/me/stats", response_model=UserStatsResponse)
async def user_stats(
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> UserStatsResponse:
    """任务统计：完成数（作品数）与收藏数分开展示。

    完成数 = 该用户所有未软删会话里 ``artifacts`` 非空的轮次数。
    """
    completed = (
        await db.execute(
            select(func.count())
            .select_from(ConversationTurn)
            .join(Conversation, ConversationTurn.conversation_id == Conversation.id)
            .where(Conversation.login_name == user.login_name)
            .where(Conversation.deleted.is_(False))
            .where(has_artifact_clause())
        )
    ).scalar_one()
    saved = (
        await db.execute(
            select(func.count())
            .select_from(ConversationTurn)
            .join(Conversation, ConversationTurn.conversation_id == Conversation.id)
            .where(Conversation.login_name == user.login_name)
            .where(ConversationTurn.saved_at.is_not(None))
        )
    ).scalar_one()
    return UserStatsResponse(completed_count=completed, saved_count=saved)


@router.get("/users/me/artifact-counts", response_model=ArtifactCountsResponse)
async def artifact_counts(
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> ArtifactCountsResponse:
    """个人空间 tab 徽章计数：一次请求返回**各能力域**产物数与收藏数。

    与逐域 ``aggregate()``（1 次会话列表 + 每会话 1 次 turns = 1+N 请求）
    口径等价但只发 2 条 SQL，故进入个人空间时即可一次性预取全部 tab 的
    徽章数字，无需逐个点开——这是本端点存在的唯一理由。

    产物数按 ``Conversation.session_type`` 分组（能力域隔离），软删会话
    不计入（与列表一致）；收藏数不过滤软删（收藏文件独立存活）。
    """
    rows = (
        await db.execute(
            select(Conversation.session_type, func.count(ConversationTurn.id))
            .select_from(ConversationTurn)
            .join(Conversation, ConversationTurn.conversation_id == Conversation.id)
            .where(Conversation.login_name == user.login_name)
            .where(Conversation.deleted.is_(False))
            .where(has_artifact_clause())
            .group_by(Conversation.session_type)
        )
    ).all()
    counts = {
        (r[0].value if hasattr(r[0], "value") else str(r[0])): int(r[1]) for r in rows
    }
    saved = (
        await db.execute(
            select(func.count())
            .select_from(ConversationTurn)
            .join(Conversation, ConversationTurn.conversation_id == Conversation.id)
            .where(Conversation.login_name == user.login_name)
            .where(ConversationTurn.saved_at.is_not(None))
        )
    ).scalar_one()
    return ArtifactCountsResponse(artifact_counts=counts, saved_count=int(saved))


@router.get("/stats/all", response_model=SiteStatsResponse)
async def site_stats(
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> SiteStatsResponse:
    """全站统计（管理员视角）：所有用户的作品数 / 收藏数聚合。

    不引入任务表：
    - 完成数 = 轮次行 ``artifacts`` 非空（JOIN 未软删会话）。
    - 收藏数 = 轮次行 ``saved_at`` 非空。
    提供按用户、按技能两个下钻维度。

    与其余端点一致加身份门槛（X-User-Login-Name 缺失 → 401），
    匿名不可读全站聚合。

    管理员门槛：本端点返回**全站** login_name / 姓名 / 作品数，属管理视角
    数据，必须限制在 ``settings.admin_login_names`` 白名单内。白名单为空表示
    无人可读（默认拒绝），避免任一登录用户枚举全站人员与产量。
    """
    _require_admin(user)
    # 全站总量
    total_completed = (
        await db.execute(
            select(func.count())
            .select_from(ConversationTurn)
            .join(Conversation, ConversationTurn.conversation_id == Conversation.id)
            .where(Conversation.deleted.is_(False))
            .where(has_artifact_clause())
        )
    ).scalar_one()
    total_saved = (
        await db.execute(
            select(func.count())
            .select_from(ConversationTurn)
            .where(ConversationTurn.saved_at.is_not(None))
        )
    ).scalar_one()

    # 按用户分组（完成数与收藏数都经会话 login_name 归属）。
    completed_by_user = (
        await db.execute(
            select(
                Conversation.login_name,
                func.max(Conversation.user_name),
                func.count(ConversationTurn.id),
            )
            .select_from(ConversationTurn)
            .join(Conversation, ConversationTurn.conversation_id == Conversation.id)
            .where(Conversation.deleted.is_(False))
            .where(Conversation.login_name != "")
            .where(has_artifact_clause())
            .group_by(Conversation.login_name)
        )
    ).all()
    saved_by_user_rows = (
        await db.execute(
            select(Conversation.login_name, func.count(ConversationTurn.id))
            .select_from(ConversationTurn)
            .join(Conversation, ConversationTurn.conversation_id == Conversation.id)
            .where(Conversation.login_name != "")
            .where(ConversationTurn.saved_at.is_not(None))
            .group_by(Conversation.login_name)
        )
    ).all()
    saved_by_user = {row[0]: row[1] for row in saved_by_user_rows}

    by_user: list[UserStatsItem] = []
    for login_name, user_name, completed in completed_by_user:
        by_user.append(
            UserStatsItem(
                login_name=login_name,
                user_name=user_name or None,
                completed_count=completed,
                saved_count=saved_by_user.pop(login_name, 0),
            )
        )
    # 仅收藏、无作品的用户补齐
    for login_name, saved in saved_by_user.items():
        by_user.append(
            UserStatsItem(
                login_name=login_name,
                user_name=None,
                completed_count=0,
                saved_count=saved,
            )
        )
    by_user.sort(key=lambda u: (u.completed_count + u.saved_count), reverse=True)

    # 按技能分组（经 Conversation.session_type 关联，
    # 再用 artifact_kind_from_session_type 得到大类 kind）。
    completed_by_skill = (
        await db.execute(
            select(
                Conversation.session_type,
                func.count(ConversationTurn.id),
            )
            .select_from(ConversationTurn)
            .join(Conversation, ConversationTurn.conversation_id == Conversation.id)
            .where(Conversation.deleted.is_(False))
            .where(has_artifact_clause())
            .group_by(Conversation.session_type)
        )
    ).all()
    saved_by_skill_rows = (
        await db.execute(
            select(Conversation.session_type, func.count(ConversationTurn.id))
            .select_from(ConversationTurn)
            .join(Conversation, ConversationTurn.conversation_id == Conversation.id)
            .where(ConversationTurn.saved_at.is_not(None))
            .group_by(Conversation.session_type)
        )
    ).all()
    saved_by_skill_rows = [
        (st, artifact_kind_from_session_type(st), n) for st, n in saved_by_skill_rows
    ]
    saved_by_skill = {(str(r[0]), r[1]): r[2] for r in saved_by_skill_rows}

    by_skill: list[SkillStatsItem] = []
    for session_type, completed in completed_by_skill:
        # 同 artifact_kind_from_session_type：str(枚举) 得到 "SessionType.XXX"，
        # 必须取 .value 才是 "design-taste-frontend" 这类技能值。
        skill = session_type.value if hasattr(session_type, "value") else str(session_type)
        kind = artifact_kind_from_session_type(session_type)
        by_skill.append(
            SkillStatsItem(
                skill=skill,
                kind=kind,
                completed_count=completed,
                saved_count=saved_by_skill.pop((skill, kind), 0),
            )
        )
    for (skill, kind), saved in saved_by_skill.items():
        by_skill.append(
            SkillStatsItem(
                skill=skill,
                kind=kind or None,
                completed_count=0,
                saved_count=saved,
            )
        )
    by_skill.sort(key=lambda s: (s.completed_count + s.saved_count), reverse=True)

    return SiteStatsResponse(
        total_completed_count=total_completed,
        total_saved_count=total_saved,
        user_count=len(by_user),
        by_user=by_user,
        by_skill=by_skill,
    )


def _to_response(turn: ConversationTurn, conv: Conversation) -> SavedArtifactResponse:
    """从轮次行 + 会话行拼收藏响应（元数据都在 artifacts 列里）。"""
    art = turn.artifacts or {}
    return SavedArtifactResponse(
        conversation_id=turn.conversation_id,
        turn_index=turn.turn_index,
        skill=(
            conv.session_type.value
            if hasattr(conv.session_type, "value")
            else str(conv.session_type)
        ),
        kind=artifact_kind_from_session_type(conv.session_type),
        title=art.get("filename"),
        filename=art.get("filename"),
        file_size_bytes=art.get("file_size_bytes"),
        saved_at=turn.saved_at,
        finished_at=turn.finished_at,
    )
