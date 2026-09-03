"""分模块使用统计的聚合层（module-usage-daily-stats）。

设计要点（详见 ``openspec/changes/add-module-usage-daily-stats/design.md``）：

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
- ``user_count`` 是**去重值、不可加**：窗口总数 MUST 对整窗重新去重，
  MUST NOT 由每日值求和。
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Conversation,
    ConversationTurn,
    ModuleAccessLog,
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

# 汇总键：承载跨模块去重后的 user_count（非三模块之和）。
PLATFORM_KEY = "__platform__"

_COUNT_FIELDS = ("access_count", "session_count", "turn_count")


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


async def distinct_users(
    db: AsyncSession,
    *,
    session_type: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> int:
    """去重用户数（口径 A：使用过任一模块 = 有访问记录 或 有过会话）。

    **不可加**：跨天 / 跨模块的总数 MUST 由本函数在整个窗口内重新去重得到，
    MUST NOT 由每日 ``user_count`` 求和得到。

    ``start`` / ``end`` 省略时表示全量累计（供 ``/v1/stats/overview`` 使用）。
    空 ``login_name`` 不计入。
    """
    access_q = select(ModuleAccessLog.login_name).where(
        ModuleAccessLog.login_name != ""
    )
    conv_q = select(Conversation.login_name).where(Conversation.login_name != "")

    if session_type is not None:
        access_q = access_q.where(ModuleAccessLog.session_type == session_type)
        conv_q = conv_q.where(
            Conversation.session_type == SessionType(session_type)
        )
    if start is not None:
        access_q = access_q.where(ModuleAccessLog.created_at >= start)
        conv_q = conv_q.where(Conversation.created_at >= start)
    if end is not None:
        access_q = access_q.where(ModuleAccessLog.created_at < end)
        conv_q = conv_q.where(Conversation.created_at < end)

    users: set[str] = set()
    users |= set((await db.execute(access_q.distinct())).scalars().all())
    users |= set((await db.execute(conv_q.distinct())).scalars().all())
    return len(users)


def _new_bucket() -> dict:
    """分桶初值：三项事件计数 + 一个去重用户集合。"""
    return {"access_count": 0, "session_count": 0, "turn_count": 0, "users": set()}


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

    其中 ``counts`` = ``{"access_count", "session_count", "turn_count", "user_count"}``。

    口径：
    - 三项事件计数：按各自时间戳归日（访问/会话用 ``created_at``，轮次用 ``started_at``），
      **不过滤软删除**；
    - ``user_count``：**当日活跃用户**去重 = 当日有访问 ∪ 当日建会话 ∪ 当日有轮次
      （空 ``login_name`` 不计）。平台汇总为跨模块去重，非三模块之和；
      窗口级为跨天去重，非每日之和（**不可加**）。
    """
    win_start, _ = day_bounds(start_date)
    _, win_end = day_bounds(end_date)

    access_rows = (
        await db.execute(
            select(
                ModuleAccessLog.session_type,
                ModuleAccessLog.login_name,
                ModuleAccessLog.created_at,
            )
            .where(ModuleAccessLog.created_at >= win_start)
            .where(ModuleAccessLog.created_at < win_end)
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
        """累加一次事件，并把用户并入该模块与当日平台两个去重集合。"""
        day_bucket = buckets.get(day)
        if day_bucket is None or session_type not in day_bucket:
            return  # 窗口外的脏数据（如时区折算后越界），直接忽略
        target = day_bucket[session_type]
        target[field] += 1
        if login_name:
            target["users"].add(login_name)
            day_bucket[PLATFORM_KEY]["users"].add(login_name)

    for session_type, login_name, ts in access_rows:
        bump(_to_local_date(ts), _st(session_type), "access_count", login_name)
    for session_type, login_name, ts in conv_rows:
        bump(_to_local_date(ts), _st(session_type), "session_count", login_name)
    for session_type, login_name, ts in turn_rows:
        bump(_to_local_date(ts), _st(session_type), "turn_count", login_name)

    # 每日平台汇总：事件计数可加；user_count 走去重集合（不求和）
    for day in days:
        platform = buckets[day][PLATFORM_KEY]
        for field in _COUNT_FIELDS:
            platform[field] = sum(
                buckets[day][st][field] for st in MODULE_SESSION_TYPES
            )

    # 窗口汇总：事件计数按天累加；user_count 对整窗去重（不可加）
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
            "session_count": bucket["session_count"],
            "turn_count": bucket["turn_count"],
            "user_count": len(bucket["users"]),
        }

    return {
        "daily": {
            day: {st: _out(buckets[day][st]) for st in keys} for day in days
        },
        "window": {st: _out(window[st]) for st in keys},
    }
