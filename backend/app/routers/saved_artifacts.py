"""个人空间：作品收藏（收藏制）与任务统计。

业务逻辑对齐（与用户确认）：
- 完成数 = 用户所有（未软删）会话里成功产出的作品级产物数 = ``turn_artifacts`` 行数，
  后端聚合，无需新增任务表。
- 收藏数 = ``saved_artifacts`` 行数，与完成数分开统计、分开展示。
- 收藏采用「引用 + 转存」：保存时把物理文件从原 ``storage_key`` 深拷贝到独立的
  ``artifact/{artifact_id}/...`` 路径，原会话软删清 MinIO 时不影响已收藏作品。
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import get_db, get_guip_user_info
from app.deps import GuipUserInfo
from app.models import (
    artifact_kind_from_session_type,
    Conversation,
    SavedArtifact,
    TurnArtifact,
)
from app.schemas import (
    SavedArtifactListResponse,
    SavedArtifactResponse,
    SiteStatsResponse,
    SkillStatsItem,
    UserStatsItem,
    UserStatsResponse,
)
from app.storage.s3 import storage_for_kind

router = APIRouter(prefix="/v1", tags=["saved-artifacts"])


async def _load_artifact_and_own(
    artifact_id: uuid.UUID, user: GuipUserInfo, db: AsyncSession
) -> tuple[TurnArtifact, Conversation]:
    """加载产物并校验归属（按会话 login_name）。

    身份头由依赖强制非空（缺失 401），login_name 由前端统一获取，
    因此不再有空值跳过归属校验的兜底。
    """
    art = await db.get(TurnArtifact, artifact_id)
    if art is None:
        raise HTTPException(status_code=404, detail="产物未找到")

    conv = await db.get(Conversation, art.conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="原会话不存在")
    if conv.login_name != user.login_name:
        raise HTTPException(status_code=403, detail="无权操作该产物")
    return art, conv


@router.post("/artifacts/{artifact_id}/save", response_model=SavedArtifactResponse, status_code=201)
async def save_artifact(
    artifact_id: uuid.UUID,
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> SavedArtifactResponse:
    """收藏作品到个人空间（幂等：同一用户重复收藏返回已有记录）。

    物理文件深拷贝到 ``artifact/{artifact_id}/{filename}``，独立于原会话存储。
    """
    # 幂等：已收藏直接返回。
    existing = (
        await db.execute(
            select(SavedArtifact).where(
                SavedArtifact.user_login == user.login_name,
                SavedArtifact.artifact_id == artifact_id,
            )
        )
    ).scalars().first()
    if existing is not None:
        return _to_response(existing)

    art, conv = await _load_artifact_and_own(artifact_id, user, db)

    dst_key = f"artifact/{artifact_id}/{art.filename or str(artifact_id)}"
    storage = storage_for_kind(art.storage_kind)
    try:
        storage.copy(art.storage_key, dst_key)
    except Exception as exc:  # 复制失败不应残留半条记录
        raise HTTPException(status_code=502, detail=f"收藏转存失败: {exc}")

    saved = SavedArtifact(
        user_login=user.login_name,
        artifact_id=art.id,
        conversation_id=conv.id,
        turn_index=art.turn_index,
        skill=conv.session_type.value if hasattr(conv.session_type, "value") else str(conv.session_type),
        kind=artifact_kind_from_session_type(conv.session_type),
        title=art.filename,
        saved_storage_key=dst_key,
        storage_kind=art.storage_kind,
        filename=art.filename,
        file_size_bytes=art.file_size_bytes,
    )
    db.add(saved)
    await db.commit()
    await db.refresh(saved)
    return _to_response(saved)


@router.delete("/artifacts/{artifact_id}/save")
async def unsave_artifact(
    artifact_id: uuid.UUID,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """取消收藏：删记录 + 删用户独立路径的物理文件（幂等）。"""
    saved = (
        await db.execute(
            select(SavedArtifact).where(
                SavedArtifact.user_login == user.login_name,
                SavedArtifact.artifact_id == artifact_id,
            )
        )
    ).scalars().first()
    if saved is None:
        return {"deleted": False}  # 幂等：本就没有收藏
    storage = storage_for_kind(saved.storage_kind)
    try:
        storage.delete(saved.saved_storage_key)
    except Exception:
        pass  # 文件已失联不应阻止取消收藏
    await db.delete(saved)
    await db.commit()
    return {"deleted": True}


@router.get("/users/me/saved-artifacts", response_model=SavedArtifactListResponse)
async def list_saved_artifacts(
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    kind: str | None = Query(default=None),
) -> SavedArtifactListResponse:
    """当前用户个人空间列表（分页，可按 kind 过滤）。"""
    where = [SavedArtifact.user_login == user.login_name]
    if kind:
        where.append(SavedArtifact.kind == kind)
    total = (
        await db.execute(select(func.count()).select_from(SavedArtifact).where(*where))
    ).scalar_one()
    rows = (
        await db.execute(
            select(SavedArtifact)
            .where(*where)
            .order_by(SavedArtifact.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    return SavedArtifactListResponse(
        items=[_to_response(r) for r in rows], total=total, limit=limit, offset=offset
    )


@router.get("/users/me/stats", response_model=UserStatsResponse)
async def user_stats(
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> UserStatsResponse:
    """任务统计：完成数（作品数）与收藏数分开展示。

    完成数 = 该用户所有未软删会话里的 turn_artifacts 行数。
    """
    completed = (
        await db.execute(
            select(func.count())
            .select_from(TurnArtifact)
            .join(Conversation, TurnArtifact.conversation_id == Conversation.id)
            .where(Conversation.login_name == user.login_name)
            .where(Conversation.deleted.is_(False))
        )
    ).scalar_one()
    saved = (
        await db.execute(
            select(func.count())
            .select_from(SavedArtifact)
            .where(SavedArtifact.user_login == user.login_name)
        )
    ).scalar_one()
    return UserStatsResponse(completed_count=completed, saved_count=saved)


@router.get("/stats/all", response_model=SiteStatsResponse)
async def site_stats(
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> SiteStatsResponse:
    """全站统计（管理员视角）：所有用户的作品数 / 收藏数聚合。

    不引入任务表：
    - 完成数 = turn_artifacts JOIN 未软删会话的行数。
    - 收藏数 = saved_artifacts 行数。
    提供按用户、按技能两个下钻维度。

    M3：与其余端点一致加身份门槛（X-User-Login-Name 缺失 → 401），
    匿名不可读全站聚合。
    """
    # 全站总量
    total_completed = (
        await db.execute(
            select(func.count())
            .select_from(TurnArtifact)
            .join(Conversation, TurnArtifact.conversation_id == Conversation.id)
            .where(Conversation.deleted.is_(False))
        )
    ).scalar_one()
    total_saved = (
        await db.execute(select(func.count()).select_from(SavedArtifact))
    ).scalar_one()

    # 按用户分组（完成数按会话 login_name，收藏数按 saved_artifacts.user_login）
    completed_by_user = (
        await db.execute(
            select(
                Conversation.login_name,
                func.max(Conversation.user_name),
                func.count(TurnArtifact.id),
            )
            .select_from(TurnArtifact)
            .join(Conversation, TurnArtifact.conversation_id == Conversation.id)
            .where(Conversation.deleted.is_(False))
            .where(Conversation.login_name != "")
            .group_by(Conversation.login_name)
        )
    ).all()
    saved_by_user_rows = (
        await db.execute(
            select(SavedArtifact.user_login, func.count(SavedArtifact.id))
            .where(SavedArtifact.user_login != "")
            .group_by(SavedArtifact.user_login)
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

    # 按技能分组（turn_artifacts 无技能字段，经 Conversation.session_type 关联，
    # 再用 artifact_kind_from_session_type 得到大类 kind）。
    completed_by_skill = (
        await db.execute(
            select(
                Conversation.session_type,
                func.count(TurnArtifact.id),
            )
            .select_from(TurnArtifact)
            .join(Conversation, TurnArtifact.conversation_id == Conversation.id)
            .where(Conversation.deleted.is_(False))
            .group_by(Conversation.session_type)
        )
    ).all()
    saved_by_skill_rows = (
        await db.execute(
            select(SavedArtifact.skill, SavedArtifact.kind, func.count(SavedArtifact.id))
            .group_by(SavedArtifact.skill, SavedArtifact.kind)
        )
    ).all()
    saved_by_skill = {(r[0], r[1]): r[2] for r in saved_by_skill_rows}

    by_skill: list[SkillStatsItem] = []
    for session_type, completed in completed_by_skill:
        skill = str(session_type)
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


def _to_response(saved: SavedArtifact) -> SavedArtifactResponse:
    return SavedArtifactResponse(
        id=saved.id,
        artifact_id=saved.artifact_id,
        conversation_id=saved.conversation_id,
        turn_index=saved.turn_index,
        skill=saved.skill,
        kind=saved.kind,
        title=saved.title,
        saved_storage_key=saved.saved_storage_key,
        storage_kind=saved.storage_kind,
        filename=saved.filename,
        file_size_bytes=saved.file_size_bytes,
        created_at=saved.created_at,
    )
