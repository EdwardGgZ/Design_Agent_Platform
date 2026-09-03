"""分模块使用统计的聚合层（module-usage-daily-stats）。

设计要点：

- **无快照表**：按日统计不落库，每次请求直接从原始表聚合。因此不存在
  "快照过期 / 需要刷新 / 并发写冲突" 等一系列问题，数据永远实时准确。
- **查询量与天数无关**：不做"一天一天查"，而是**窗口内一次性取数**（3 条查询），
  再在 Python 侧按 ``(日期 × 模块)`` 分桶。代价是查询成本正比于**窗口内数据量**
  而非天数（小窗口极快，超大窗口需另做优化）。
- 归日时区固定 ``Asia/Shanghai``，且在 **Python 侧**算 ``[start, end)`` 半开区间、
  并在 Python 侧把时间戳折算成日期，**不使用数据库特有的日期函数** ——
  生产是 PostgreSQL（TIMESTAMPTZ），测试是 SQLite（无 ``AT TIME ZONE``），
  这样两端行为一致且可单测。
- ``session_count`` / ``turn_count`` **不过滤软删除**（沿用累计口径）。
- 按日 ``turn_count`` 数 ``conversation_turns`` 行数（按 ``started_at`` 归日），
  **不是** ``SUM(conversations.turn_count)`` —— 后者是每会话累计值，无法归日。
- 用户维度拆成两个指标，各有单一数据源，互不求并集：
  - ``active_user_count``（活跃量）来自点击侧的按日聚合，最小粒度内去重、
    **向上可加**（跨模块 / 跨天求和，属人次口径）；
  - ``actual_user_count``（实际量）来自会话侧的 ``login_name``，身份信息
    本来就有，跨模块与跨天**均可去重、不可加**。
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Conversation,
    ConversationTurn,
    ModuleAccessDaily,
    ModuleAccessUserMark,
    SessionType,
)

# 归日时区（用户确认固定值）。中国全境无夏令时，固定 UTC+8 等价且无歧义。
_TZ = timezone(timedelta(hours=8))

# 三个受统计模块的 session_type 值（与 routers/stats.py 的 _MODULE_KEYS 对齐）。
MODULE_SESSION_TYPES: tuple[str, ...] = (
    "design-taste-frontend",
    "drawio-skill",
    "hyperframes",
)

# 汇总键：承载跨模块去重后的 actual_user_count（非三模块之和）。
PLATFORM_KEY = "__platform__"

_COUNT_FIELDS = ("access_count", "active_user_count", "session_count", "turn_count")


def _st(value: object) -> str:
    """把会话表的 session_type（枚举对象或字符串）统一成字符串值。"""
    return value.value if hasattr(value, "value") else str(value)


def day_bounds(day: date) -> tuple[datetime, datetime]:
    """返回某日（Asia/Shanghai）对应的 ``[start, end)`` 半开区间。

    两个返回值均为**带时区的 UTC** datetime：

    - PostgreSQL 侧列是 TIMESTAMPTZ，与带时区值按绝对时刻精确比较；
    - SQLite 侧 DATETIME 的 bind processor 忽略 tzinfo 并按挂钟时间格式化，
      与 ``CURRENT_TIMESTAMP`` 写入的 UTC 挂钟值同基准，行为一致。
    """
    start_local = datetime.combine(day, time.min, tzinfo=_TZ)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def today_in_tz() -> date:
    """当前 Asia/Shanghai 日期（归日基准）。"""
    return datetime.now(_TZ).date()


def _to_local_date(ts: datetime) -> date:
    """把数据库返回的时间戳折算成 Asia/Shanghai 日期（归日基准）。

    PostgreSQL（TIMESTAMPTZ）返回**带时区**值；SQLite 返回**朴素**值，
    其存储的是 UTC 挂钟（由 ``CURRENT_TIMESTAMP`` 写入），故按 UTC 解释。
    与 ``day_bounds`` 的 UTC 边界同一基准。
    """
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(_TZ).date()


async def active_users(db: AsyncSession, *, session_type: str | None = None) -> int:
    """活跃量：进入过模块的去重用户数（点击侧，供累计口径使用）。

    数据源是**恒定大小**的 ``module_access_user_mark``（一行一个用户），
    不随时间增长。``session_type`` 省略时为跨模块整体去重值，
    MUST NOT 由三模块求和得到。
    """
    q = select(ModuleAccessUserMark.login_name)
    if session_type is not None:
        q = q.where(ModuleAccessUserMark.session_type == session_type)
    return len(set((await db.execute(q.distinct())).scalars().all()))


async def actual_users(db: AsyncSession, *, session_type: str | None = None) -> int:
    """实际量：产生过会话的去重用户数（会话侧，供累计口径使用）。

    沿用累计口径，**不过滤软删除**；空 ``login_name`` 不计入。
    ``session_type`` 省略时为跨模块整体去重值，MUST NOT 由三模块求和得到。
    """
    q = select(Conversation.login_name).where(Conversation.login_name != "")
    if session_type is not None:
        q = q.where(Conversation.session_type == SessionType(session_type))
    return len(set((await db.execute(q.distinct())).scalars().all()))


def _new_bucket() -> dict:
    """分桶初值：四项可加计数 + 一个实际用户去重集合。

    ``users`` **只**由会话 / 轮次侧填充（这两侧本就有 ``login_name``）；
    活跃量是点击侧聚合好的数字，直接进 ``active_user_count``，不进集合 ——
    两者数据源不同，不做并集。
    """
    return {
        "access_count": 0,
        "active_user_count": 0,
        "session_count": 0,
        "turn_count": 0,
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
          "daily":  {date: {session_type: counts}},   # 含 PLATFORM_KEY 汇总键
          "window": {session_type: counts},           # 整窗汇总，含 PLATFORM_KEY
        }

    其中 ``counts`` = ``{"access_count", "active_user_count", "session_count",
    "turn_count", "actual_user_count"}``。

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
                ConversationTurn.started_at,
            )
            .select_from(ConversationTurn)
            .join(Conversation, ConversationTurn.conversation_id == Conversation.id)
            .where(ConversationTurn.started_at >= win_start)
            .where(ConversationTurn.started_at < win_end)
        )
    ).all()

    total_days = (end_date - start_date).days + 1
    days = [start_date + timedelta(days=offset) for offset in range(total_days)]
    keys = (*MODULE_SESSION_TYPES, PLATFORM_KEY)
    buckets: dict[date, dict[str, dict]] = {
        day: {st: _new_bucket() for st in keys} for day in days
    }

    def bump(day: date, session_type: str, field: str, login_name: str) -> None:
        """累加一次会话 / 轮次事件，并把用户并入该模块与当日平台两个去重集合。"""
        day_bucket = buckets.get(day)
        if day_bucket is None or session_type not in day_bucket:
            return  # 窗口外的脏数据（如时区折算后越界），直接忽略
        target = day_bucket[session_type]
        target[field] += 1
        if login_name:
            target["users"].add(login_name)
            day_bucket[PLATFORM_KEY]["users"].add(login_name)

    # 访问侧：读聚合值直接落桶，不逐行 bump，也不进 users 集合。
    for day, session_type, access_count, active_user_count in access_rows:
        session_type = _st(session_type)
        day_bucket = buckets.get(day)
        if day_bucket is None or session_type not in day_bucket:
            continue  # 窗口外的脏数据，直接忽略
        target = day_bucket[session_type]
        target["access_count"] = access_count
        target["active_user_count"] = active_user_count

    for session_type, login_name, ts in conv_rows:
        bump(_to_local_date(ts), _st(session_type), "session_count", login_name)
    for session_type, login_name, ts in turn_rows:
        bump(_to_local_date(ts), _st(session_type), "turn_count", login_name)

    # 每日平台汇总：四项计数可加（活跃量为人次口径）；实际量走去重集合（不求和）
    for day in days:
        platform = buckets[day][PLATFORM_KEY]
        for field in _COUNT_FIELDS:
            platform[field] = sum(
                buckets[day][st][field] for st in MODULE_SESSION_TYPES
            )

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
            "actual_user_count": len(bucket["users"]),
        }

    return {
        "daily": {
            day: {st: _out(buckets[day][st]) for st in keys} for day in days
        },
        "window": {st: _out(window[st]) for st in keys},
    }
