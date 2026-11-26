"""分模块使用统计的聚合层（module-usage-daily-stats）。

设计要点：

- **无快照表**：按日统计不落库，每次请求直接从原始表聚合。因此不存在
  "快照过期 / 需要刷新 / 并发写冲突" 等一系列问题，数据永远实时准确。
- **查询量与天数无关**：不做"一天一天查"，而是**窗口内一次性取数**（3 条查询），
  再在 Python 侧按 ``(日期 × 模块)`` 分桶。代价是查询成本正比于**窗口内数据量**
  而非天数（小窗口极快，超大窗口需另做优化）。
- 归日时区固定 ``Asia/Shanghai``，且在 **Python 侧**算 ``[start, end)`` 半开区间、
  并在 Python 侧把时间戳折算成日期，**不使用数据库特有的日期函数**
  （生产与单测均为 PostgreSQL TIMESTAMPTZ，语义一致、可单测）。
- ``session_count`` / ``turn_count`` **不过滤软删除**（沿用累计口径）。
- 按日 ``turn_count`` 数 ``conversation_turns`` 行数（按 ``started_at`` 归日），
  **不是** ``SUM(conversations.turn_count)`` —— 后者是每会话累计值，无法归日。
- 按日 ``artifact_count``（成果数）数 **artifacts 有值的轮次**
  （``json_typeof(artifacts) != 'null'``，一轮恰好一个产物）。UI / drawio /
  视频**每个轮次都计数**：产物裁剪（``supervisor._prune_artifact_turns``）
  只删存储对象并把 ``storage_key`` 置 None，**其余元数据保留**（artifacts
  仍非空，"该轮曾生成产物"可考）；轮次历史 / 下载按 ``storage_key`` 判定
  现役产物，前端仍只展示最新一轮。软删除 / 会话终结整体清空 artifacts，
  该会话轮次不再计入（与"成果已删"的自然语义一致）。
  ⚠️ JSON 列默认 ``none_as_null=False``，Python ``None`` 落库为
  **JSON ``null``** 而非 SQL ``NULL``，故用 ``json_typeof`` 统一排除两种 null
  （SQL NULL 时 ``json_typeof`` 返回 SQL NULL，比较为未知，行同样被过滤）。
- 用户维度拆成两个指标，各有单一数据源，互不求并集：
  - ``active_user_count``（活跃量）来自点击侧的按日聚合，最小粒度内去重、
    **向上可加**（跨模块 / 跨天求和，属人次口径）；
  - ``actual_user_count``（实际量）来自会话侧的 ``login_name``，身份信息
    本来就有，跨模块与跨天**均可去重、不可加**。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import (
    Conversation,
    ConversationTurn,
    ModuleAccessDaily,
    ModuleAccessUserMark,
    SessionType,
)
from app.stats.queries import has_artifact_clause

# 归日时区（用户确认固定值）。中国全境无夏令时，固定 UTC+8 等价且无歧义。
_TZ = timezone(timedelta(hours=8))

# 统计白名单解析兜底（settings.stats_module_types 全非法时的回退值，
# 与该属性内兜底一致，仅供类型标注/文档参考）。
DEFAULT_MODULE_SESSION_TYPES: tuple[str, ...] = (
    "design-taste-frontend",
    "design-taste-frontend-edit",
    "drawio-skill",
    "hyperframes",
)


def module_session_types() -> tuple[str, ...]:
    """统计模块白名单（settings.stats_modules 的解析结果）。

    埋点入口与聚合读取均以此为准：未列入的模块完全不参与统计（含
    totals 跨模块去重）。每次调用实时解析，便于配置热改与单测覆盖。
    """
    return settings.stats_module_types

# 汇总键：承载跨模块去重后的 actual_user_count（非三模块之和）。
PLATFORM_KEY = "__platform__"

# 五项可加计数：访问 / 活跃（人次口径）/ 会话 / 轮次 / 成果（有产物的轮次）。
_COUNT_FIELDS = (
    "access_count",
    "active_user_count",
    "session_count",
    "turn_count",
    "artifact_count",
)


def _st(value: object) -> str:
    """把会话表的 session_type（枚举对象或字符串）统一成字符串值。"""
    return value.value if hasattr(value, "value") else str(value)


def day_bounds(day: date) -> tuple[datetime, datetime]:
    """返回某日（Asia/Shanghai）对应的 ``[start, end)`` 半开区间。

    返回值为**带时区的 UTC** datetime —— 列类型是 TIMESTAMPTZ，
    SQLAlchemy / 驱动按绝对时刻与数据库比较，时区语义由 Python 侧统一折算。
    """
    start_local = datetime.combine(day, time.min, tzinfo=_TZ)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def today_in_tz() -> date:
    """当前 Asia/Shanghai 日期（归日基准）。"""
    return datetime.now(_TZ).date()


def _to_local_date(ts: datetime) -> date:
    """把数据库返回的时间戳折算成 Asia/Shanghai 日期（归日基准）。

    TIMESTAMPTZ 返回带时区值，直接按绝对时刻折算；与 ``day_bounds``
    的 UTC 边界同一基准。
    """
    return ts.astimezone(_TZ).date()


async def active_users(
    db: AsyncSession, *, session_types: str | Sequence[str] | None = None
) -> int:
    """活跃量：进入过模块的去重用户数（点击侧，供累计口径使用）。

    数据源是**恒定大小**的 ``module_access_user_mark``（一行一个用户），
    不随时间增长。``session_types`` 省略时为**全表**去重值（调用方传白名单
    才能得到"跨统计模块整体去重"），MUST NOT 由各模块求和得到。
    """
    q = select(ModuleAccessUserMark.login_name)
    if session_types is not None:
        values = (session_types,) if isinstance(session_types, str) else tuple(session_types)
        q = q.where(ModuleAccessUserMark.session_type.in_(values))
    return len(set((await db.execute(q.distinct())).scalars().all()))


async def actual_users(
    db: AsyncSession, *, session_types: str | Sequence[str] | None = None
) -> int:
    """实际量：产生过会话的去重用户数（会话侧，供累计口径使用）。

    沿用累计口径，**不过滤软删除**；空 ``login_name`` 不计入。
    ``session_types`` 省略时为**全表**去重值（调用方传白名单才能限定
    统计模块 —— 未列入白名单的模块会话不得影响 totals），MUST NOT 由
    各模块求和得到。
    """
    q = select(Conversation.login_name).where(Conversation.login_name != "")
    if session_types is not None:
        values = (session_types,) if isinstance(session_types, str) else tuple(session_types)
        q = q.where(Conversation.session_type.in_([SessionType(v) for v in values]))
    return len(set((await db.execute(q.distinct())).scalars().all()))


def _new_bucket() -> dict:
    """分桶初值：五项可加计数 + 一个实际用户去重集合。

    ``users`` **只**由会话 / 轮次侧填充（这两侧本就有 ``login_name``）；
    活跃量是点击侧聚合好的数字，直接进 ``active_user_count``，不进集合 ——
    两者数据源不同，不做并集。
    """
    return {
        "access_count": 0,
        "active_user_count": 0,
        "session_count": 0,
        "turn_count": 0,
        "artifact_count": 0,
        "users": set(),
    }


async def aggregate_window(
    db: AsyncSession, start_date: date, end_date: date
) -> dict:
    """按日统计：窗口内一次性取数，在 Python 侧按 ``(日期 × 模块)`` 分桶。

    只发 **3 条**查询（访问 / 会话 / 轮次各一条），与窗口天数无关。

    返回结构：

    ::

        {
          "daily":       {date: {session_type: counts}},   # 含 PLATFORM_KEY 汇总键
          "window":      {session_type: counts},           # 整窗汇总，含 PLATFORM_KEY
          "daily_users": {date: {login_name: user_detail}}, # 逐日按用户下钻（会话侧）
        }

    其中 ``counts`` = ``{"access_count", "active_user_count", "session_count",
    "turn_count", "artifact_count", "actual_user_count"}``；
    ``user_detail`` = ``{"user_name", "modules": {session_type: {"session_count",
    "turn_count", "artifact_count"}}}``。

    ``daily_users`` **只含会话侧三项**（会话 / 轮次 / 成果）：点击侧的
    ``access_count`` / ``active_user_count`` 按 (日 × 模块) 聚合、**不落
    ``login_name``**（见 ``app/stats/recorder`` 与 ``ModuleAccessUserMark``），
    无法归到具体用户，故按用户下钻不下发这两项。空 ``login_name`` 不进
    ``daily_users``（与"空名计入事件计数、不计入用户数"口径一致）。

    口径：
    - 会话 / 轮次：按各自时间戳归日（会话用 ``created_at``，轮次用 ``started_at``），
      **不过滤软删除**；
    - 访问侧不再扫描逐次点击，直接读 ``module_access_daily`` 聚合好的数字
      （按 ``day`` 主键范围扫描，查询量与点击次数无关）；
    - ``active_user_count``（活跃量）：点击侧数字，最小粒度内已按人去重，
      **跨模块 / 跨天可加**（人次口径）；
    - ``actual_user_count``（实际量）：当日建会话 ∪ 当日有轮次的去重用户
      （空 ``login_name`` 不计）。平台汇总为跨模块去重、窗口级为跨天去重，
      **不可加**。
    """
    win_start, _ = day_bounds(start_date)
    _, win_end = day_bounds(end_date)

    access_rows = (
        await db.execute(
            select(
                ModuleAccessDaily.day,
                ModuleAccessDaily.session_type,
                ModuleAccessDaily.access_count,
                ModuleAccessDaily.active_user_count,
            )
            .where(ModuleAccessDaily.day >= start_date)
            .where(ModuleAccessDaily.day <= end_date)
        )
    ).all()

    conv_rows = (
        await db.execute(
            select(
                Conversation.session_type,
                Conversation.login_name,
                Conversation.user_name,
                Conversation.created_at,
            )
            .where(Conversation.created_at >= win_start)
            .where(Conversation.created_at < win_end)
        )
    ).all()

    turn_rows = (
        await db.execute(
            select(
                Conversation.session_type,
                Conversation.login_name,
                Conversation.user_name,
                ConversationTurn.started_at,
                # 是否有产物元数据：以「artifacts 含 filename 键」为单一口径
                # （见 stats.queries.has_artifact_clause）—— 同时排除 JSON null 纯聊天轮
                # 与历史脏存根 {storage_key:null}；被裁剪的真实产物轮仍计数。
                has_artifact_clause(),
            )
            .select_from(ConversationTurn)
            .join(Conversation, ConversationTurn.conversation_id == Conversation.id)
            .where(ConversationTurn.started_at >= win_start)
            .where(ConversationTurn.started_at < win_end)
        )
    ).all()

    total_days = (end_date - start_date).days + 1
    days = [start_date + timedelta(days=offset) for offset in range(total_days)]
    mods = module_session_types()
    keys = (*mods, PLATFORM_KEY)
    buckets: dict[date, dict[str, dict]] = {
        day: {st: _new_bucket() for st in keys} for day in days
    }
    # 逐日按用户下钻（仅会话侧）：day -> login_name -> {user_name, modules:
    # {session_type: {session_count, turn_count, artifact_count}}}。
    user_detail: dict[date, dict[str, dict]] = {}

    def bump(
        day: date,
        session_type: str,
        field: str,
        login_name: str,
        user_name: str,
        *,
        has_artifact: bool = False,
    ) -> None:
        """累加一次会话 / 轮次事件，并把用户并入该模块与当日平台两个去重集合。

        ``has_artifact`` 仅轮次侧传入：为真时同时累加 ``artifact_count``
        （成果数，口径见模块 docstring）。非空 ``login_name`` 同步落
        用户明细（日 × 用户 × 模块 的会话侧计数）。
        """
        day_bucket = buckets.get(day)
        if day_bucket is None or session_type not in day_bucket:
            return  # 窗口外的脏数据（如时区折算后越界），直接忽略
        target = day_bucket[session_type]
        target[field] += 1
        if has_artifact:
            target["artifact_count"] += 1
        if login_name:
            target["users"].add(login_name)
            day_bucket[PLATFORM_KEY]["users"].add(login_name)
            u = user_detail.setdefault(day, {}).setdefault(
                login_name,
                {"user_name": user_name or None, "modules": {}},
            )
            if not u["user_name"] and user_name:
                u["user_name"] = user_name
            m = u["modules"].setdefault(
                session_type,
                {"session_count": 0, "turn_count": 0, "artifact_count": 0},
            )
            m[field] += 1
            if has_artifact:
                m["artifact_count"] += 1

    # 访问侧：读聚合值直接落桶，不逐行 bump，也不进 users 集合。
    for day, session_type, access_count, active_user_count in access_rows:
        session_type = _st(session_type)
        day_bucket = buckets.get(day)
        if day_bucket is None or session_type not in day_bucket:
            continue  # 窗口外的脏数据，直接忽略
        target = day_bucket[session_type]
        target["access_count"] = access_count
        target["active_user_count"] = active_user_count

    for session_type, login_name, user_name, ts in conv_rows:
        bump(
            _to_local_date(ts), _st(session_type), "session_count", login_name, user_name
        )
    for session_type, login_name, user_name, ts, has_artifact in turn_rows:
        bump(
            _to_local_date(ts),
            _st(session_type),
            "turn_count",
            login_name,
            user_name,
            has_artifact=bool(has_artifact),
        )

    # 每日平台汇总：四项计数可加（活跃量为人次口径）；实际量走去重集合（不求和）
    for day in days:
        platform = buckets[day][PLATFORM_KEY]
        for field in _COUNT_FIELDS:
            platform[field] = sum(buckets[day][st][field] for st in mods)

    # 窗口汇总：四项计数按天累加；实际量对整窗去重（不可加）
    window: dict[str, dict] = {st: _new_bucket() for st in keys}
    for day in days:
        for st in keys:
            src = buckets[day][st]
            for field in _COUNT_FIELDS:
                window[st][field] += src[field]
            window[st]["users"] |= src["users"]

    def _out(bucket: dict) -> dict:
        return {
            "access_count": bucket["access_count"],
            "active_user_count": bucket["active_user_count"],
            "session_count": bucket["session_count"],
            "turn_count": bucket["turn_count"],
            "artifact_count": bucket["artifact_count"],
            "actual_user_count": len(bucket["users"]),
        }

    return {
        "daily": {
            day: {st: _out(buckets[day][st]) for st in keys} for day in days
        },
        "window": {st: _out(window[st]) for st in keys},
        "daily_users": {day: user_detail.get(day, {}) for day in days},
    }


async def turn_depth_users(
    db: AsyncSession, *, session_types: str | Sequence[str] | None = None
) -> dict:
    """多轮深度：曾做到第 2 轮 / 第 3 轮的去重用户数（累计口径）。

    ``turn_index`` 从 **0** 开始编号（见 ``session/turn.py`` 的写入逻辑）：
    第 1 轮 = 0、第 2 轮 = 1、第 3 轮 = 2。因此「做到第 2 轮」等价于
    该会话存在 ``turn_index >= 1`` 的轮次。

    实现先按 ``(session_type, login_name)`` 取 ``max(turn_index)``，
    再判阈值 —— 同一用户在多个会话里反复追问只算一人，同一用户在同一
    模块的多个会话也合并成一行。返回结构::

        {
          "by_module": {session_type: {"round2_user_count": n, "round3_user_count": n}},
          "platform": {"round2_user_count": n, "round3_user_count": n},
        }

    ``platform`` 是**跨模块去重**值（同一用户在两个模块都做到第 2 轮只算
    一人），MUST NOT 由各模块求和得到。

    只统计**发起过**的轮次，不区分 status：用户追问到第 2 轮这个行为本身
    已经发生，即便该轮随后失败，也说明他有继续使用的意愿。空 ``login_name``
    不计入（与其它用户指标口径一致）。
    """
    q = (
        select(
            Conversation.session_type,
            Conversation.login_name,
            func.max(ConversationTurn.turn_index),
        )
        .select_from(ConversationTurn)
        .join(Conversation, ConversationTurn.conversation_id == Conversation.id)
        .where(Conversation.login_name != "")
        .group_by(Conversation.session_type, Conversation.login_name)
    )
    if session_types is not None:
        values = (session_types,) if isinstance(session_types, str) else tuple(session_types)
        q = q.where(Conversation.session_type.in_([SessionType(v) for v in values]))

    rows = (await db.execute(q)).all()

    # session_type -> login_name -> 该用户在此模块达到过的最大轮次序号
    depth: dict[str, dict[str, int]] = {}
    # login_name -> 跨模块达到过的最大轮次序号（用于平台整体去重）
    platform_depth: dict[str, int] = {}
    for session_type, login_name, max_index in rows:
        st = _st(session_type)
        idx = int(max_index or 0)
        per_module = depth.setdefault(st, {})
        if idx > per_module.get(login_name, -1):
            per_module[login_name] = idx
        if idx > platform_depth.get(login_name, -1):
            platform_depth[login_name] = idx

    def _counts(per_user: dict[str, int]) -> dict[str, int]:
        values = per_user.values()
        return {
            "round2_user_count": sum(1 for v in values if v >= 1),
            "round3_user_count": sum(1 for v in values if v >= 2),
        }

    return {
        "by_module": {st: _counts(per_user) for st, per_user in depth.items()},
        "platform": _counts(platform_depth),
    }


async def cumulative_artifact_counts(db: AsyncSession) -> dict[str, int]:
    """累计口径的各模块成果数（artifacts 有值的轮次数，供 ``/overview`` 使用）。

    数据源与口径同 ``aggregate_window`` 的 ``artifact_count``：数 artifacts
    有值的轮次（``json_typeof(artifacts) != 'null'``，同时排除 SQL NULL 与
    JSON "null"；被裁剪轮的 stub 元数据仍计数），JOIN ``conversations`` 取
    ``session_type`` 分组。三模块均按每轮计数。
    """
    rows = (
        await db.execute(
            select(
                Conversation.session_type,
                func.count(ConversationTurn.id),
            )
            .select_from(ConversationTurn)
            .join(Conversation, ConversationTurn.conversation_id == Conversation.id)
            .where(has_artifact_clause())
            .group_by(Conversation.session_type)
        )
    ).all()
    return {_st(r[0]): int(r[1]) for r in rows}
