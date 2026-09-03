"""分模块使用统计的测试用例。

覆盖 spec `module-usage-stats`（累计口径，含 `user_count`）：
- 初始三模块零值；
- 埋点后 access_count 递增（累计，不按用户去重）；
- 创建 Session 后 session_count 递增；
- 多轮对话后 turn_count 递增；
- **软删除 Session 后 session_count / turn_count 不减少**（不过滤 deleted）；
- 三个模块各自独立统计；
- `user_count` 去重、`totals` 跨模块整体去重、空 login_name 不计入；
- 非法 session_type 422、身份头缺失 401。

覆盖 spec `module-usage-daily-stats`（按日统计，**无快照表**，实时聚合）：
- 按日 turn_count 数 `conversation_turns` 行数（而非累计 `SUM(turn_count)`）；
- `daily` 日期升序、恰好 n 天、无数据日为 0；
- `days` 默认 7 与上限 1000；
- **同一用户多天活跃时区间 user_count 为 1（不可加）**；
- 数据实时可见（新增数据后无需任何刷新即反映）；
- 身份头缺失 401；刷新端点已随快照表一并移除（404）。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select

from app.models import (
    Conversation,
    ConversationTurn,
    ModuleAccessLog,
    SessionType,
)
from app.stats.aggregator import today_in_tz

HEADERS = {"X-User-Login-Name": "test-user"}

# 归日时区（与 app/stats/aggregator.py 一致）
_TZ = timezone(timedelta(hours=8))


async def _record_access(db, session_type: str, count: int = 1) -> None:
    for _ in range(count):
        db.add(ModuleAccessLog(session_type=session_type, login_name="test-user"))
    await db.commit()


async def _add_conversation(
    db,
    session_type: SessionType,
    turn_count: int = 0,
    *,
    deleted: bool = False,
) -> None:
    db.add(
        Conversation(
            id=uuid.uuid4(),
            session_type=session_type,
            turn_count=turn_count,
            deleted=deleted,
        )
    )
    await db.commit()


async def _overview(client) -> dict:
    resp = await client.get("/v1/stats/overview", headers=HEADERS)
    assert resp.status_code == 200
    return resp.json()


def _by_key(data: dict, key: str) -> dict:
    return next(m for m in data["modules"] if m["key"] == key)


# ── 累计口径（GET /v1/stats/overview）───────────────────────────────


async def test_overview_initial_zero(client):
    data = await _overview(client)
    assert len(data["modules"]) == 3
    for key in ("ui", "drawio", "video"):
        item = _by_key(data, key)
        assert (item["access_count"], item["session_count"], item["turn_count"]) == (0, 0, 0)
        assert item["user_count"] == 0
    assert data["totals"] == {
        "access_count": 0,
        "session_count": 0,
        "turn_count": 0,
        "user_count": 0,
    }


async def test_record_access_increments_access_count(client, db_session):
    await _record_access(db_session, "design-taste-frontend", count=2)
    await _record_access(db_session, "drawio-skill", count=1)

    data = await _overview(client)
    assert _by_key(data, "ui")["access_count"] == 2
    assert _by_key(data, "drawio")["access_count"] == 1
    assert _by_key(data, "video")["access_count"] == 0
    assert data["totals"]["access_count"] == 3


async def test_session_count_accumulates(client, db_session):
    await _add_conversation(db_session, SessionType.DESIGN_TASTE_FRONTEND)
    await _add_conversation(db_session, SessionType.DESIGN_TASTE_FRONTEND)
    await _add_conversation(db_session, SessionType.HYPERFRAMES)

    data = await _overview(client)
    assert _by_key(data, "ui")["session_count"] == 2
    assert _by_key(data, "video")["session_count"] == 1
    assert _by_key(data, "drawio")["session_count"] == 0
    assert data["totals"]["session_count"] == 3


async def test_turn_count_accumulates(client, db_session):
    await _add_conversation(db_session, SessionType.DESIGN_TASTE_FRONTEND, turn_count=5)
    await _add_conversation(db_session, SessionType.HYPERFRAMES, turn_count=3)

    data = await _overview(client)
    assert _by_key(data, "ui")["turn_count"] == 5
    assert _by_key(data, "video")["turn_count"] == 3
    assert _by_key(data, "drawio")["turn_count"] == 0
    assert data["totals"]["turn_count"] == 8


async def test_soft_deleted_not_deducted(client, db_session):
    """核心验收：软删除 Session 后 session_count / turn_count 不减少。"""
    await _add_conversation(db_session, SessionType.DESIGN_TASTE_FRONTEND, turn_count=3)
    await _add_conversation(db_session, SessionType.DESIGN_TASTE_FRONTEND, turn_count=2)
    data_before = await _overview(client)
    assert _by_key(data_before, "ui")["session_count"] == 2
    assert _by_key(data_before, "ui")["turn_count"] == 5

    # 软删除其中一个会话（deleted=true），类似 DELETE 接口的置位行为
    convs = (await db_session.execute(select(Conversation))).scalars().all()
    convs[0].deleted = True
    await db_session.commit()

    data_after = await _overview(client)
    assert _by_key(data_after, "ui")["session_count"] == 2
    assert _by_key(data_after, "ui")["turn_count"] == 5
    # 会话未设 login_name（空串）→ 不计入 user_count
    assert data_after["totals"] == {
        "access_count": 0,
        "session_count": 2,
        "turn_count": 5,
        "user_count": 0,
    }


async def test_modules_isolated(client, db_session):
    """三个模块各自独立统计，互不串扰。"""
    await _record_access(db_session, "hyperframes", count=4)
    await _add_conversation(db_session, SessionType.DESIGN_TASTE_FRONTEND, turn_count=5)
    await _add_conversation(db_session, SessionType.DRAWIO_SKILL, turn_count=2, deleted=True)

    data = await _overview(client)
    ui = _by_key(data, "ui")
    drawio = _by_key(data, "drawio")
    video = _by_key(data, "video")
    assert (ui["access_count"], ui["session_count"], ui["turn_count"]) == (0, 1, 5)
    # drawio 会话虽被软删除，仍计入累计 session/turn（且与 access 无关）
    assert (drawio["access_count"], drawio["session_count"], drawio["turn_count"]) == (0, 1, 2)
    assert (video["access_count"], video["session_count"], video["turn_count"]) == (4, 0, 0)
    # 访问记录的 login_name 为 "test-user"，会话未设 login_name（空串不计入）
    assert (ui["user_count"], drawio["user_count"], video["user_count"]) == (0, 0, 1)
    assert data["totals"] == {
        "access_count": 4,
        "session_count": 2,
        "turn_count": 7,
        "user_count": 1,
    }


async def test_invalid_session_type_422(client):
    resp = await client.post(
        "/v1/stats/module-access",
        json={"session_type": "unknown-module"},
        headers=HEADERS,
    )
    assert resp.status_code == 422


async def test_missing_identity_401(client, db_session):
    resp = await client.get("/v1/stats/overview")
    assert resp.status_code == 401
    resp = await client.post("/v1/stats/module-access", json={"session_type": "drawio-skill"})
    assert resp.status_code == 401
    # 未写入任何记录
    rows = (await db_session.execute(select(ModuleAccessLog))).scalars().all()
    assert len(rows) == 0


# ── ④user_count（去重口径）──────────────────────────────────────────


async def test_overview_user_count_dedupes(client, db_session):
    """access_count 按次数累计，user_count 按用户去重。"""
    now = _at(date(2026, 9, 1))
    await _record_access_at(db_session, "design-taste-frontend", "alice", now, count=3)
    await _record_access_at(db_session, "design-taste-frontend", "bob", now, count=1)

    ui = _by_key(await _overview(client), "ui")
    assert ui["access_count"] == 4
    assert ui["user_count"] == 2


async def test_overview_totals_user_count_platform_dedupe(client, db_session):
    """totals.user_count 为跨模块整体去重，MUST NOT 为三模块之和。"""
    now = _at(date(2026, 9, 1))
    await _record_access_at(db_session, "design-taste-frontend", "alice", now)
    await _record_access_at(db_session, "drawio-skill", "alice", now)

    data = await _overview(client)
    assert _by_key(data, "ui")["user_count"] == 1
    assert _by_key(data, "drawio")["user_count"] == 1
    assert data["totals"]["user_count"] == 1  # 非 2


async def test_empty_login_name_not_counted_as_user(client, db_session):
    """空 login_name 计入事件计数，但不计入 user_count。"""
    now = _at(date(2026, 9, 1))
    await _record_access_at(db_session, "design-taste-frontend", "", now, count=2)

    ui = _by_key(await _overview(client), "ui")
    assert ui["access_count"] == 2
    assert ui["user_count"] == 0


# ── 按日统计（GET /v1/stats/daily，无快照表 / 实时聚合）─────────────


def _at(day: date, hour: int = 10) -> datetime:
    """构造 Asia/Shanghai 某天某时对应的 **UTC 带时区** datetime。

    与 ``aggregator.day_bounds`` 同一基准：PostgreSQL 按绝对时刻比较，
    SQLite 按格式化后的 UTC 挂钟比较，两端行为一致。
    """
    return datetime.combine(day, time(hour=hour), tzinfo=_TZ).astimezone(timezone.utc)


async def _record_access_at(
    db, session_type: str, login_name: str, created_at: datetime, count: int = 1
) -> None:
    for _ in range(count):
        db.add(
            ModuleAccessLog(
                session_type=session_type,
                login_name=login_name,
                created_at=created_at,
            )
        )
    await db.commit()


async def _daily(client, **params) -> dict:
    resp = await client.get("/v1/stats/daily", params=params, headers=HEADERS)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_daily_turn_count_counts_turn_rows(client, db_session):
    """按日 turn_count 数 conversation_turns 行数，而非累计 SUM(turn_count)。

    本用例同时固化了与累计口径的已知差异：会话 turn_count=2 但只落 1 行轮次时，
    按日口径为 1（累计口径为 2）。见 design.md「按日 turn_count 数行数」决策。
    """
    today = today_in_tz()
    conv = Conversation(
        id=uuid.uuid4(),
        session_type=SessionType.HYPERFRAMES,
        login_name="alice",
        turn_count=2,
    )
    db_session.add(conv)
    await db_session.flush()
    db_session.add(
        ConversationTurn(
            id=uuid.uuid4(),
            conversation_id=conv.id,
            turn_index=0,
            prompt="生成一个视频",
            started_at=_at(today),
        )
    )
    await db_session.commit()

    data = await _daily(client, days=1)
    video = next(m for m in data["daily"][-1]["by_module"] if m["key"] == "video")
    assert video["turn_count"] == 1
    assert video["session_count"] == 1
    assert video["user_count"] == 1


async def test_daily_user_count_not_summable(client, db_session):
    """核心：同一用户多天活跃，区间 user_count 为 1，MUST NOT 为天数之和。"""
    today = today_in_tz()
    for offset in (2, 1, 0):
        await _record_access_at(
            db_session,
            "design-taste-frontend",
            "alice",
            _at(today - timedelta(days=offset)),
        )

    data = await _daily(client, days=3)

    assert len(data["daily"]) == 3
    assert [d["totals"]["user_count"] for d in data["daily"]] == [1, 1, 1]
    assert data["totals"]["user_count"] == 1     # 不可加
    assert data["totals"]["access_count"] == 3   # 可加


async def test_daily_ascending_and_zero_filled(client, db_session):
    """daily 按日期升序、恰好 n 天；无数据的日期为 0。"""
    data = await _daily(client, days=5)

    assert len(data["daily"]) == 5
    dates = [d["date"] for d in data["daily"]]
    assert dates == sorted(dates)
    assert data["range"]["start_date"] == dates[0]
    assert data["range"]["end_date"] == dates[-1]
    for item in data["daily"]:
        assert item["totals"]["access_count"] == 0
        assert item["totals"]["session_count"] == 0
        assert item["totals"]["turn_count"] == 0
        assert item["totals"]["user_count"] == 0
        assert len(item["by_module"]) == 3


async def test_daily_default_days_and_clamp(client, db_session):
    """days 默认 7；超过 1000 按 1000 处理（而非报错）。"""
    data = await _daily(client)
    assert data["range"]["days"] == 7
    assert len(data["daily"]) == 7

    clamped = await _daily(client, days=5000)
    assert clamped["range"]["days"] == 1000
    assert len(clamped["daily"]) == 1000


async def test_daily_is_realtime_without_refresh(client, db_session):
    """无快照表：新增数据后无需任何刷新，立即在按日统计中反映。"""
    today = today_in_tz()
    await _record_access_at(db_session, "hyperframes", "bob", _at(today), count=2)

    first = await _daily(client, days=1)
    video = next(m for m in first["daily"][-1]["by_module"] if m["key"] == "video")
    assert video["access_count"] == 2

    # 再产生 3 次访问，不做任何刷新操作
    await _record_access_at(db_session, "hyperframes", "bob", _at(today), count=3)

    second = await _daily(client, days=1)
    video = next(m for m in second["daily"][-1]["by_module"] if m["key"] == "video")
    assert video["access_count"] == 5        # 2 + 3，实时
    assert second["totals"]["user_count"] == 1


async def test_daily_requires_identity_401(client, db_session):
    resp = await client.get("/v1/stats/daily")
    assert resp.status_code == 401


async def test_refresh_endpoint_removed(client):
    """快照表与刷新端点已随方案 B 一并移除（breaking change，记录在案）。"""
    resp = await client.post("/v1/stats/daily/refresh", headers=HEADERS)
    assert resp.status_code == 404
