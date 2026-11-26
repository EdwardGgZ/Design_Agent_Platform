"""分模块使用统计：模块访问埋点（access_count 数据源）与聚合读取。

统计口径（与现有 ``/v1/stats/all`` 的 ``site_stats`` 不同）：
- ``access_count``：每次进入模块 +1，累计统计，不按用户去重。
- ``session_count``：累计创建的 Session 数（``conversations`` 行数按
  ``session_type`` 分组，**不过滤 ``deleted``**——Session 被软删除也不扣除）。
- ``turn_count``：累计对话轮数（``SUM(conversations.turn_count)``，**同样
  不过滤 ``deleted``**——软删除不影响历史统计）。
- ``artifact_count``：成果数，artifacts 有值的轮次行数（一轮一个产物；
  三模块均按每轮计数，口径见 ``app/stats/aggregator`` 模块 docstring）。
- 用户维度拆成两个指标，各有单一数据源，**互不求并集**：
  - ``active_user_count``（活跃量）：进入过模块的去重用户（点击侧）。累计值
    来自恒定大小的 ``module_access_user_mark``；按日值来自 ``module_access_daily``
    的聚合列，**向上可加**（人次口径）。
  - ``actual_user_count``（实际量）：产生过会话的去重用户（会话侧，
    ``COUNT(DISTINCT login_name)``）。跨模块 / 跨天**均可去重、不可加**。

按日统计见 ``GET /v1/stats/daily``：
**无快照表**，每次请求按 ``Asia/Shanghai`` 归日、在 Python 侧算
``[start, end)`` 边界后窗口取数再分桶，因此数据**永远实时准确**，
不存在"快照过期 / 需要刷新 / 并发写冲突"等问题。
"""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.db.models import Conversation, ModuleAccessDaily
from app.deps import GuipUserInfo, get_guip_user_info
from app.schemas import (
    DailyStatsItem,
    ModuleAccessRequest,
    ModuleStatsItem,
    ModuleStatsOverview,
    ModuleStatsOverviewItem,
    StatsDailyResponse,
    StatsRange,
    StatsTotals,
    StatsWindowTotals,
    UserDailyStatsItem,
    UserModuleStatsItem,
)
from app.stats.aggregator import (
    PLATFORM_KEY,
    active_users,
    actual_users,
    aggregate_window,
    cumulative_artifact_counts,
    module_session_types,
    today_in_tz,
    turn_depth_users,
)
from app.stats.recorder import record_access

router = APIRouter(prefix="/v1", tags=["stats"])

# 已知模块的展示短名（与 frontend/src/platform/registry.tsx 对齐）。
_KNOWN_KEYS = {
    "design-taste-frontend": "ui",
    "design-taste-frontend-edit": "ui-edit",
    "drawio-skill": "drawio",
    "hyperframes": "video",
}


def _module_keys() -> dict[str, str]:
    """统计白名单（settings.stats_modules）内 session_type -> 展示短名。

    UI 生成与 UI 编辑各有短名（ui / ui-edit）；白名单新增的其它类型以
    完整 session_type 作为 key（前端按 key 区分模块，值稳定即可）。
    """
    return {st: _KNOWN_KEYS.get(st, st) for st in module_session_types()}


def _build_by_user(
    day_users: dict, module_keys: dict[str, str]
) -> list[UserDailyStatsItem]:
    """把某日的会话侧用户明细转成 ``by_user``（跨模块汇总 + 分模块）。

    仅含会话 / 轮次 / 成果：点击侧（访问 / 活跃）按 (日 × 模块) 聚合、
    不落 ``login_name``，无法归人，因此不出现在用户下钻中。分模块按
    白名单模块固定顺序；用户按 (轮次, 会话, 成果) 倒序、同序按
    ``login_name`` 升序，保证输出稳定。
    """
    items: list[UserDailyStatsItem] = []
    for login_name, info in day_users.items():
        by_module: list[UserModuleStatsItem] = []
        tot_s = tot_t = tot_a = 0
        for session_type in module_keys:  # 白名单模块固定顺序
            m = info["modules"].get(session_type)
            if not m:
                continue
            by_module.append(
                UserModuleStatsItem(
                    key=module_keys[session_type],
                    session_type=session_type,
                    session_count=m["session_count"],
                    turn_count=m["turn_count"],
                    artifact_count=m["artifact_count"],
                )
            )
            tot_s += m["session_count"]
            tot_t += m["turn_count"]
            tot_a += m["artifact_count"]
        items.append(
            UserDailyStatsItem(
                login_name=login_name,
                user_name=info.get("user_name"),
                session_count=tot_s,
                turn_count=tot_t,
                artifact_count=tot_a,
                by_module=by_module,
            )
        )
    items.sort(
        key=lambda u: (-u.turn_count, -u.session_count, -u.artifact_count, u.login_name)
    )
    return items

# ?days= 的默认值与上限（默认 7、上限 1000，超限按 1000 处理而非报错）。
DEFAULT_DAYS = 7
MAX_DAYS = 1000


@router.post("/stats/module-access", status_code=201)
async def record_module_access(
    body: ModuleAccessRequest,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """前端进入模块时上报一次访问（埋点）。

    不保存每次点击的原始记录：只把 ``module_access_daily`` 当天那一行
    ``access_count`` +1，并在该用户当天首次进入时把 ``active_user_count`` +1。
    """
    await record_access(db, body.session_type.value, user.login_name)
    return {"ok": True}


@router.get("/stats/overview", response_model=ModuleStatsOverview)
async def stats_overview(
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> ModuleStatsOverview:
    """分模块返回访问数 / 会话数 / 对话轮数 / 用户数（累计口径，软删除不扣除）。

    另给出多轮深度 ``round2_user_count`` / ``round3_user_count``：曾做到
    第 2 轮 / 第 3 轮的去重用户数（``turn_index >= 1`` / ``>= 2``，序号从 0
    开始）。模块值为模块内去重、合计为跨模块去重，均不可由各模块求和得到。
    """
    # 1) access_count：module_access_daily 按 session_type 求和
    #    （读按日聚合值，不再对逐次点击全表 COUNT）
    access_rows = (
        await db.execute(
            select(
                ModuleAccessDaily.session_type,
                func.coalesce(func.sum(ModuleAccessDaily.access_count), 0),
            ).group_by(ModuleAccessDaily.session_type)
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

    # 3) artifact_count（成果数）：artifacts 有值的轮次行数（累计口径）。
    #    三模块均按每轮计数，口径见 aggregator.cumulative_artifact_counts。
    artifact_map = await cumulative_artifact_counts(db)

    module_keys = _module_keys()

    # 4) 多轮深度：一次查询覆盖所有模块（按 (模块, 用户) 取最大轮次序号），
    #    避免在下面的循环里逐模块各查一次。platform 为跨模块去重值。
    depth = await turn_depth_users(db, session_types=tuple(module_keys))

    modules: list[ModuleStatsOverviewItem] = []
    for session_type, key in module_keys.items():
        module_depth = depth["by_module"].get(session_type, {})
        modules.append(
            ModuleStatsOverviewItem(
                key=key,
                session_type=session_type,
                access_count=access_map.get(session_type, 0),
                session_count=session_map.get(session_type, 0),
                turn_count=turn_map.get(session_type, 0),
                artifact_count=artifact_map.get(session_type, 0),
                # 4) 活跃量（点击侧）/ 实际量（会话侧），各自独立统计不做并集。
                active_user_count=await active_users(db, session_types=session_type),
                actual_user_count=await actual_users(db, session_types=session_type),
                round2_user_count=module_depth.get("round2_user_count", 0),
                round3_user_count=module_depth.get("round3_user_count", 0),
            )
        )

    totals = {
        "access_count": sum(m.access_count for m in modules),
        "session_count": sum(m.session_count for m in modules),
        "turn_count": sum(m.turn_count for m in modules),
        "artifact_count": sum(m.artifact_count for m in modules),
        # 两个用户指标均为跨统计模块整体去重，MUST NOT 由各模块求和得到；
        # MUST 限定统计白名单 —— 未列入模块（如 minimax-h3-prompt-writing）
        # 的会话 / 埋点不得影响 totals（否则"排除模块"的配置语义失效）。
        "active_user_count": await active_users(db, session_types=tuple(module_keys)),
        "actual_user_count": await actual_users(db, session_types=tuple(module_keys)),
        # 多轮深度同样是跨模块去重值，不求和。
        "round2_user_count": depth["platform"]["round2_user_count"],
        "round3_user_count": depth["platform"]["round3_user_count"],
    }
    return ModuleStatsOverview(modules=modules, totals=totals)


@router.get("/stats/daily", response_model=StatsDailyResponse)
async def stats_daily(
    days: int = Query(default=DEFAULT_DAYS, ge=1),
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> StatsDailyResponse:
    """最近 n 日的按日统计：**先区间总数，后逐日详情**（daily 按日期降序）。

    ``days`` 默认 7、上限 1000（超限按 1000 处理）。无数据的日期为 0，
    ``daily`` 恰好含 n 天；**逐日从最近（今天）排到最早**。

    每个日期内部除了 ``by_module``（模块维度、含访问/活跃），还给出
    ``by_user``（逐用户下钻，**仅会话侧**：会话/轮次/成果）—— 访问/活跃
    是按 (日 × 模块) 聚合、不落 ``login_name``，无法归到具体用户。

    每次请求实时聚合（无快照表）：窗口内一次性取数后在 Python 侧分桶，
    查询量与天数无关。``actual_user_count`` **不可加** —— 区间总数对整窗重新
    去重，MUST NOT 由每日值求和；``active_user_count`` 则相反，区间为逐日之和。
    """
    span = min(max(days, 1), MAX_DAYS)
    today = today_in_tz()
    start_date = today - timedelta(days=span - 1)

    agg = await aggregate_window(db, start_date, today)
    module_keys = _module_keys()

    daily: list[DailyStatsItem] = []
    # 逆序输出：从最近（今天）排到最早。逐日桶本身与顺序无关（按日期取值）。
    for offset in range(span - 1, -1, -1):
        day = start_date + timedelta(days=offset)
        day_bucket = agg["daily"][day]
        modules = [
            ModuleStatsItem(
                key=module_keys[session_type],
                session_type=session_type,
                **day_bucket[session_type],
            )
            for session_type in module_keys
        ]
        platform = day_bucket[PLATFORM_KEY]
        daily.append(
            DailyStatsItem(
                date=day,
                # 当天汇总只给计数：三模块明细在下面同级的 by_module，避免重复下发。
                totals=StatsTotals(
                    access_count=platform["access_count"],
                    session_count=platform["session_count"],
                    turn_count=platform["turn_count"],
                    artifact_count=platform["artifact_count"],
                    active_user_count=platform["active_user_count"],
                    # 当天跨模块去重值（非三模块之和）
                    actual_user_count=platform["actual_user_count"],
                ),
                by_module=modules,
                # 逐用户下钻（仅会话侧：会话/轮次/成果）
                by_user=_build_by_user(agg["daily_users"].get(day, {}), module_keys),
            )
        )

    window = agg["window"]
    by_module = [
        ModuleStatsItem(
            key=module_keys[session_type],
            session_type=session_type,
            **window[session_type],
        )
        for session_type in module_keys
    ]
    totals = StatsWindowTotals(
        access_count=window[PLATFORM_KEY]["access_count"],
        session_count=window[PLATFORM_KEY]["session_count"],
        turn_count=window[PLATFORM_KEY]["turn_count"],
        artifact_count=window[PLATFORM_KEY]["artifact_count"],
        active_user_count=window[PLATFORM_KEY]["active_user_count"],
        # 区间整体跨天去重值（非每日之和）
        actual_user_count=window[PLATFORM_KEY]["actual_user_count"],
        by_module=by_module,
    )
    return StatsDailyResponse(
        range=StatsRange(days=span, start_date=start_date, end_date=today),
        totals=totals,
        daily=daily,
    )
