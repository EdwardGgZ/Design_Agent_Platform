"""分模块使用统计：模块访问埋点（access_count 数据源）与聚合读取。

统计口径（与现有 ``/v1/stats/all`` 的 ``site_stats`` 不同，见
OpenSpec change add-module-usage-stats / spec module-usage-stats）：
- ``access_count``：每次进入模块 +1，累计统计，不按用户去重。
- ``session_count``：累计创建的 Session 数（``conversations`` 行数按
  ``session_type`` 分组，**不过滤 ``deleted``**——Session 被软删除也不扣除）。
- ``turn_count``：累计对话轮数（``SUM(conversations.turn_count)``，**同样
  不过滤 ``deleted``**——软删除不影响历史统计）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import GuipUserInfo, get_db, get_guip_user_info
from app.models import Conversation, ModuleAccessLog
from app.schemas import (
    ModuleAccessRequest,
    ModuleStatsItem,
    ModuleStatsOverview,
)

router = APIRouter(prefix="/v1", tags=["stats"])

# 固定模块清单：SessionType 枚举值 -> 展示短名（与 frontend/src/platform/registry.tsx 对齐）。
_MODULE_KEYS = {
    "design-taste-frontend": "ui",
    "drawio-skill": "drawio",
    "hyperframes": "video",
}


@router.post("/stats/module-access", status_code=201)
async def record_module_access(
    body: ModuleAccessRequest,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """前端进入模块时写入一条访问记录（埋点，每次进入 +1）。"""
    db.add(
        ModuleAccessLog(
            session_type=body.session_type.value,
            login_name=user.login_name,
        )
    )
    await db.commit()
    return {"ok": True}


@router.get("/stats/overview", response_model=ModuleStatsOverview)
async def stats_overview(
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> ModuleStatsOverview:
    """分模块返回访问数 / 会话数 / 对话轮数（累计口径，软删除不扣除）。"""
    # 1) access_count：module_access_log 按 session_type 计数
    access_rows = (
        await db.execute(
            select(ModuleAccessLog.session_type, func.count(ModuleAccessLog.id)).group_by(
                ModuleAccessLog.session_type
            )
        )
    ).all()
    access_map = {str(r[0]): int(r[1]) for r in access_rows}

    # 2) session_count + turn_count：conversations 按 session_type 聚合。
    #    MUST NOT 过滤 deleted=false —— 累计统计，软删除不扣除。
    conv_rows = (
        await db.execute(
            select(
                Conversation.session_type,
                func.count(Conversation.id),
                func.coalesce(func.sum(Conversation.turn_count), 0),
            ).group_by(Conversation.session_type)
        )
    ).all()
    session_map: dict[str, int] = {}
    turn_map: dict[str, int] = {}
    for r in conv_rows:
        st = r[0].value if hasattr(r[0], "value") else str(r[0])
        session_map[st] = int(r[1])
        turn_map[st] = int(r[2])

    modules: list[ModuleStatsItem] = []
    for session_type, key in _MODULE_KEYS.items():
        modules.append(
            ModuleStatsItem(
                key=key,
                session_type=session_type,
                access_count=access_map.get(session_type, 0),
                session_count=session_map.get(session_type, 0),
                turn_count=turn_map.get(session_type, 0),
            )
        )

    totals = {
        "access_count": sum(m.access_count for m in modules),
        "session_count": sum(m.session_count for m in modules),
        "turn_count": sum(m.turn_count for m in modules),
    }
    return ModuleStatsOverview(modules=modules, totals=totals)
