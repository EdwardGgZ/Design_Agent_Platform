"""分模块使用统计的测试用例。

覆盖 spec `module-usage-stats`（累计口径）：
- 初始三模块零值；
- 埋点后 access_count 递增（累计，不按用户去重）；
- 创建 Session 后 session_count 递增；
- 多轮对话后 turn_count 递增；
- **软删除 Session 后 session_count / turn_count 不减少**（不过滤 deleted）；
- 三个模块各自独立统计；
- 活跃量（点击侧）与实际量（会话侧）各自去重、互不求并集；
- `totals` 跨模块整体去重、空 login_name 不计入；
- 非法 session_type 422、身份头缺失 401。

覆盖 spec `module-usage-daily-stats`（按日统计，**无快照表**，实时聚合）：
- 按日 turn_count 数 `conversation_turns` 行数（而非累计 `SUM(turn_count)`）；
- `daily` 日期降序（今天在前）、恰好 n 天、无数据日为 0；
- 逐日 `by_user` 按用户下钻（仅会话侧：会话/轮次/成果，可分模块；
  访问/活跃点击侧不落 login_name，不入 by_user）；
- `days` 默认 7 与上限 1000；
- 活跃量**可加**（区间为逐日之和，人天口径）；
- **同一用户多天实际使用时区间 actual_user_count 为 1（不可加）**；
- 按日 `artifact_count`（成果数）数 artifacts 有值的轮次：三模块均按每轮
  计数，视频旧轮被裁剪（stub，仅清 storage_key）仍计数；
- 数据实时可见（新增数据后无需任何刷新即反映）；
- 身份头缺失 401；刷新端点不属于本接口面（404）。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select

from app.config import settings
from app.db.models import (
    Conversation,
    ConversationTurn,
    ModuleAccessDaily,
    SessionType,
)
from app.stats.aggregator import today_in_tz
from app.stats.recorder import record_access

HEADERS = {"X-User-Login-Name": "test-user"}

# 归日时区（与 app/stats/aggregator.py 一致）
_TZ = timezone(timedelta(hours=8))


def _to_local_date(ts: datetime) -> date:
    """把带时区时间折算成 Asia/Shanghai 日期（与 aggregator 同一归日基准）。"""
    return ts.astimezone(_TZ).date()


async def _record_access(db, session_type: str, count: int = 1) -> None:
    """同一用户 "test-user" 在当天进入模块 count 次。"""
    for _ in range(count):
        await record_access(db, session_type, "test-user")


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


async def _add_turn(
    db,
    session_type: SessionType,
    login_name: str,
    started_at: datetime,
) -> None:
    """建一个带 login_name 的会话 + 一轮，用于构造"实际使用量"数据。

    会话与轮次都归到 ``started_at`` 这一天，使 ``session_count`` /
    ``turn_count`` / ``actual_user_count`` 在同一天同时可见。
    """
    conv = Conversation(
        id=uuid.uuid4(),
        session_type=session_type,
        login_name=login_name,
        turn_count=1,
        created_at=started_at,
    )
    db.add(conv)
    await db.flush()
    db.add(
        ConversationTurn(
            id=uuid.uuid4(),
            conversation_id=conv.id,
            turn_index=0,
            prompt="生成一个页面",
            started_at=started_at,
        )
    )
    await db.commit()


async def _add_session_with_turns(
    db, session_type: SessionType, login_name: str, turns: int
) -> None:
    """建一个会话并写入 ``turns`` 轮（``turn_index`` 从 0 递增）。

    用于构造多轮深度：``turns=1`` 只有第 1 轮，``turns=3`` 表示做到过第 3 轮。
    轮次状态一律默认（RUNNING）—— 深度统计只看是否发起过，不看成败。
    """
    conv = Conversation(
        id=uuid.uuid4(),
        session_type=session_type,
        login_name=login_name,
        turn_count=turns,
    )
    db.add(conv)
    await db.flush()
    now = datetime.now(_TZ)
    for index in range(turns):
        db.add(
            ConversationTurn(
                id=uuid.uuid4(),
                conversation_id=conv.id,
                turn_index=index,
                prompt=f"第 {index + 1} 轮",
                started_at=now,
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
    assert len(data["modules"]) == 4
    for key in ("ui", "ui-edit", "drawio", "video"):
        item = _by_key(data, key)
        assert (
            item["access_count"],
            item["session_count"],
            item["turn_count"],
            item["artifact_count"],
        ) == (0, 0, 0, 0)
        assert (item["active_user_count"], item["actual_user_count"]) == (0, 0)
    assert data["totals"] == {
        "access_count": 0,
        "session_count": 0,
        "turn_count": 0,
        "artifact_count": 0,
        "active_user_count": 0,
        "actual_user_count": 0,
        "round2_user_count": 0,
        "round3_user_count": 0,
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
    # 会话未设 login_name（空串）→ 不计入实际用户量
    assert data_after["totals"] == {
        "access_count": 0,
        "session_count": 2,
        "turn_count": 5,
        "artifact_count": 0,
        "active_user_count": 0,
        "actual_user_count": 0,
        "round2_user_count": 0,
        "round3_user_count": 0,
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
    # 访问记录的 login_name 为 "test-user"，会话未设 login_name（空串不计入）：
    # 活跃量只来自点击侧（video=1），实际量只来自会话侧（全为 0）。
    assert (ui["active_user_count"], drawio["active_user_count"], video["active_user_count"]) == (0, 0, 1)
    assert (ui["actual_user_count"], drawio["actual_user_count"], video["actual_user_count"]) == (0, 0, 0)
    assert data["totals"] == {
        "access_count": 4,
        "session_count": 2,
        "turn_count": 7,
        "artifact_count": 0,
        "active_user_count": 1,
        "actual_user_count": 0,
        "round2_user_count": 0,
        "round3_user_count": 0,
    }


async def test_round_depth_users_dedup(client, db_session):
    """多轮深度：第 2/3 轮用户数按人去重，序号从 0 起，合计跨模块去重。

    构造：
    - alice 在 ui 做满 3 轮 → 第 2、第 3 轮都算她；
    - bob 在 ui 做 2 轮 → 只算第 2 轮；
    - carol 在 ui 只做 1 轮 → 两个指标都不算；
    - alice 又在 drawio 做 2 轮 → drawio 模块内算 1 人，但合计仍只有 1 个 alice。
    """
    ui = SessionType.DESIGN_TASTE_FRONTEND
    drawio = SessionType.DRAWIO_SKILL
    await _add_session_with_turns(db_session, ui, "alice", 3)
    await _add_session_with_turns(db_session, ui, "bob", 2)
    await _add_session_with_turns(db_session, ui, "carol", 1)
    await _add_session_with_turns(db_session, drawio, "alice", 2)

    data = await _overview(client)
    ui_item = _by_key(data, "ui")
    assert ui_item["round2_user_count"] == 2  # alice, bob
    assert ui_item["round3_user_count"] == 1  # alice
    drawio_item = _by_key(data, "drawio")
    assert drawio_item["round2_user_count"] == 1  # alice
    assert drawio_item["round3_user_count"] == 0
    # 合计是跨模块去重值：alice 在两个模块都做到第 2 轮，合计只算一人
    assert data["totals"]["round2_user_count"] == 2
    assert data["totals"]["round3_user_count"] == 1


async def test_round_depth_same_user_multiple_sessions(client, db_session):
    """同一用户在同一模块开多个会话：各会话最大轮次不叠加，只算一人一次。

    深度看的是「达到过的最大轮次」，不是轮次条数 —— 两个各 2 轮的会话
    不会把用户抬成「做到第 3 轮」。
    """
    ui = SessionType.DESIGN_TASTE_FRONTEND
    await _add_session_with_turns(db_session, ui, "dave", 2)
    await _add_session_with_turns(db_session, ui, "dave", 2)

    ui_item = _by_key(await _overview(client), "ui")
    assert ui_item["round2_user_count"] == 1
    assert ui_item["round3_user_count"] == 0


async def test_invalid_session_type_422(client):
    resp = await client.post(
        "/v1/stats/module-access",
        json={"session_type": "unknown-module"},
        headers=HEADERS,
    )
    assert resp.status_code == 422


# ── 统计白名单（STATS_MODULES）：未列入模块完全不参与统计 ────────────


async def test_minimax_module_excluded_by_default(client, db_session):
    """默认白名单（四个统计模块）下，minimax-h3-prompt-writing 完全不参与统计。

    覆盖三层口径：
    - 埋点入口：该类型 session_type 返回 422（不被 schema 白名单接受）；
    - 模块明细：/overview 不出现该类型模块行；
    - totals：该模块的会话（含 login_name）不得影响跨模块去重的
      actual_user_count 与任何合计计数（回归：totals 曾全表过滤导致泄漏）。
    """
    # 会话侧：产生一条 minimax 会话 + 一轮（带 login_name）
    await _add_turn(
        db_session,
        SessionType.MINIMAX_H3_PROMPT_WRITING,
        "alice",
        _at(date(2026, 9, 1)),
    )
    # 点击侧：直接落一行脏数据（模拟白名单放开期间的历史埋点）
    db_session.add(
        ModuleAccessDaily(
            day=date(2026, 9, 1),
            session_type="minimax-h3-prompt-writing",
            access_count=7,
            active_user_count=1,
        )
    )
    await db_session.commit()

    # 埋点入口 422
    resp = await client.post(
        "/v1/stats/module-access",
        json={"session_type": "minimax-h3-prompt-writing"},
        headers=HEADERS,
    )
    assert resp.status_code == 422

    data = await _overview(client)
    assert len(data["modules"]) == 4
    assert all(m["session_type"] != "minimax-h3-prompt-writing" for m in data["modules"])
    assert data["totals"]["session_count"] == 0
    assert data["totals"]["turn_count"] == 0
    assert data["totals"]["access_count"] == 0
    assert data["totals"]["active_user_count"] == 0
    assert data["totals"]["actual_user_count"] == 0

    daily = await _daily(client, days=7)
    assert all(
        m["session_type"] != "minimax-h3-prompt-writing"
        for d in daily["daily"]
        for m in d["by_module"]
    )
    assert daily["totals"]["actual_user_count"] == 0


async def test_edit_module_tracked_by_default(client, db_session):
    """默认白名单含编辑专区：埋点 201，overview 独立一行（key=ui-edit）。

    生成与编辑分开计：编辑的会话不得被并到 ``ui`` 名下，totals 为两者之和。
    """
    resp = await client.post(
        "/v1/stats/module-access",
        json={"session_type": "design-taste-frontend-edit"},
        headers=HEADERS,
    )
    assert resp.status_code == 201

    await _add_turn(
        db_session,
        SessionType.DESIGN_TASTE_FRONTEND_EDIT,
        "bob",
        _at(date(2026, 9, 1)),
    )

    data = await _overview(client)
    edit = _by_key(data, "ui-edit")
    assert edit["session_type"] == "design-taste-frontend-edit"
    assert (edit["access_count"], edit["session_count"], edit["turn_count"]) == (1, 1, 1)

    # 生成专区不被编辑数据污染
    ui = _by_key(data, "ui")
    assert (ui["access_count"], ui["session_count"], ui["turn_count"]) == (0, 0, 0)

    assert data["totals"]["access_count"] == 1
    assert data["totals"]["session_count"] == 1
    assert data["totals"]["turn_count"] == 1


async def test_stats_modules_config_can_include_new_module(
    client, db_session, monkeypatch
):
    """STATS_MODULES 纳入新模块后，埋点与聚合即时按白名单统计。"""
    monkeypatch.setattr(
        settings,
        "stats_modules",
        "design-taste-frontend,drawio-skill,hyperframes,minimax-h3-prompt-writing",
    )

    resp = await client.post(
        "/v1/stats/module-access",
        json={"session_type": "minimax-h3-prompt-writing"},
        headers=HEADERS,
    )
    assert resp.status_code == 201
    await _add_turn(
        db_session,
        SessionType.MINIMAX_H3_PROMPT_WRITING,
        "alice",
        _at(date(2026, 9, 1)),
    )

    data = await _overview(client)
    assert len(data["modules"]) == 4
    item = next(
        m for m in data["modules"] if m["session_type"] == "minimax-h3-prompt-writing"
    )
    assert item["key"] == "minimax-h3-prompt-writing"  # 未知类型以完整值作展示 key
    assert item["access_count"] == 1
    assert item["active_user_count"] == 1
    assert item["session_count"] == 1
    assert item["turn_count"] == 1
    assert data["totals"]["session_count"] == 1
    assert data["totals"]["actual_user_count"] == 1


async def test_missing_identity_401(client, db_session):
    resp = await client.get("/v1/stats/overview")
    assert resp.status_code == 401
    resp = await client.post("/v1/stats/module-access", json={"session_type": "drawio-skill"})
    assert resp.status_code == 401
    # 未写入任何记录
    rows = (await db_session.execute(select(ModuleAccessDaily))).scalars().all()
    assert len(rows) == 0


# ── ④user_count（去重口径）──────────────────────────────────────────


async def test_overview_active_user_count_dedupes(client, db_session):
    """access_count 按次数累计，活跃量按用户去重（每天每人只计一次）。"""
    now = _at(date(2026, 9, 1))
    await _record_access_at(db_session, "design-taste-frontend", "alice", now, count=3)
    await _record_access_at(db_session, "design-taste-frontend", "bob", now, count=1)

    ui = _by_key(await _overview(client), "ui")
    assert ui["access_count"] == 4
    assert ui["active_user_count"] == 2
    # 没有任何会话 → 实际量为 0（两个指标各有单一数据源，互不求并集）
    assert ui["actual_user_count"] == 0


async def test_overview_totals_active_user_count_platform_dedupe(client, db_session):
    """totals.active_user_count 为跨模块整体去重，MUST NOT 为三模块之和。"""
    now = _at(date(2026, 9, 1))
    await _record_access_at(db_session, "design-taste-frontend", "alice", now)
    await _record_access_at(db_session, "drawio-skill", "alice", now)

    data = await _overview(client)
    assert _by_key(data, "ui")["active_user_count"] == 1
    assert _by_key(data, "drawio")["active_user_count"] == 1
    assert data["totals"]["active_user_count"] == 1  # 非 2


async def test_empty_login_name_not_counted_as_user(client, db_session):
    """空 login_name 计入事件计数，但不计入活跃量。"""
    now = _at(date(2026, 9, 1))
    await _record_access_at(db_session, "design-taste-frontend", "", now, count=2)

    ui = _by_key(await _overview(client), "ui")
    assert ui["access_count"] == 2
    assert ui["active_user_count"] == 0


# ── 按日统计（GET /v1/stats/daily，无快照表 / 实时聚合）─────────────


def _at(day: date, hour: int = 10) -> datetime:
    """构造 Asia/Shanghai 某天某时对应的 **UTC 带时区** datetime。

    与 ``aggregator.day_bounds`` 同一基准：TIMESTAMPTZ 按绝对时刻比较，
    生产与单测语义一致。
    """
    return datetime.combine(day, time(hour=hour), tzinfo=_TZ).astimezone(timezone.utc)


async def _record_access_at(
    db, session_type: str, login_name: str, created_at: datetime, count: int = 1
) -> None:
    """在 `created_at` 对应的 Asia/Shanghai 日期上报 count 次进入模块。

    埋点已改为按日聚合：``created_at`` 只用于折算归日，不再落库成逐次记录。
    """
    for _ in range(count):
        await record_access(
            db, session_type, login_name, day=_to_local_date(created_at)
        )


async def _daily(client, **params) -> dict:
    resp = await client.get("/v1/stats/daily", params=params, headers=HEADERS)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _daily_by_key(day_data: dict, key: str) -> dict:
    return next(m for m in day_data["by_module"] if m["key"] == key)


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
    video = _daily_by_key(data["daily"][-1], "video")
    assert video["turn_count"] == 1
    assert video["session_count"] == 1
    # 该轮无产物 → 成果数为 0
    assert video["artifact_count"] == 0
    # 实际量来自会话侧；无点击记录 → 活跃量为 0
    assert video["actual_user_count"] == 1
    assert video["active_user_count"] == 0


async def test_daily_active_user_count_is_summable(client, db_session):
    """活跃量为点击侧聚合数字，向上可加：同一用户三天活跃 → 区间为 3（人天）。"""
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
    assert [d["totals"]["active_user_count"] for d in data["daily"]] == [1, 1, 1]
    assert data["totals"]["active_user_count"] == 3   # 可加（人天口径）
    assert data["totals"]["access_count"] == 3        # 可加


async def test_daily_actual_user_count_not_summable(client, db_session):
    """核心：同一用户多天实际使用，区间 actual_user_count 为 1，MUST NOT 为天数之和。

    会话侧本就有 ``login_name``，跨天去重是免费的 —— 该不变量被完整保留。
    """
    today = today_in_tz()
    for offset in (2, 1, 0):
        await _add_turn(
            db_session,
            SessionType.DESIGN_TASTE_FRONTEND,
            "alice",
            _at(today - timedelta(days=offset)),
        )

    data = await _daily(client, days=3)

    assert len(data["daily"]) == 3
    assert [d["totals"]["actual_user_count"] for d in data["daily"]] == [1, 1, 1]
    assert data["totals"]["actual_user_count"] == 1   # 不可加
    assert data["totals"]["access_count"] == 0        # 纯会话，无点击


async def test_daily_descending_and_zero_filled(client, db_session):
    """daily 按日期降序（今天在前）、恰好 n 天；无数据日为 0、by_user 为空。"""
    data = await _daily(client, days=5)

    assert len(data["daily"]) == 5
    dates = [d["date"] for d in data["daily"]]
    assert dates == sorted(dates, reverse=True)
    assert data["range"]["end_date"] == dates[0]
    assert data["range"]["start_date"] == dates[-1]
    for item in data["daily"]:
        assert item["totals"]["access_count"] == 0
        assert item["totals"]["session_count"] == 0
        assert item["totals"]["turn_count"] == 0
        assert item["totals"]["artifact_count"] == 0
        assert item["totals"]["active_user_count"] == 0
        assert item["totals"]["actual_user_count"] == 0
        assert len(item["by_module"]) == 4
        assert item["by_user"] == []


async def test_daily_totals_carries_no_by_module(client, db_session):
    """回归：逐日条目的三模块明细只出现一次，MUST NOT 在 ``totals`` 内重复下发。

    约定结构（见 README「按日读取」）：区间明细为 ``totals.by_module``，
    逐日明细为 ``daily[].by_module``；``daily[].totals`` 只含 6 项计数。
    """
    await _record_access(db_session, "hyperframes", count=2)

    data = await _daily(client, days=1)

    assert set(data["totals"]) == {
        "access_count",
        "session_count",
        "turn_count",
        "artifact_count",
        "active_user_count",
        "actual_user_count",
        "by_module",
    }
    day = data["daily"][-1]
    assert "by_module" in day
    assert "by_user" in day
    assert set(day["totals"]) == {
        "access_count",
        "session_count",
        "turn_count",
        "artifact_count",
        "active_user_count",
        "actual_user_count",
    }
    # 区间明细与逐日明细内容一致（同一份数据，只是一处下发）
    assert data["totals"]["by_module"] == day["by_module"]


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
    video = _daily_by_key(first["daily"][-1], "video")
    assert video["access_count"] == 2

    # 再产生 3 次访问，不做任何刷新操作
    await _record_access_at(db_session, "hyperframes", "bob", _at(today), count=3)

    second = await _daily(client, days=1)
    video = _daily_by_key(second["daily"][-1], "video")
    assert video["access_count"] == 5        # 2 + 3，实时
    # 同一用户当天进入 5 次，活跃量仍为 1（每天每人只去重一次）
    assert video["active_user_count"] == 1
    assert second["totals"]["active_user_count"] == 1


async def test_daily_requires_identity_401(client, db_session):
    resp = await client.get("/v1/stats/daily")
    assert resp.status_code == 401


async def test_refresh_endpoint_removed(client):
    """刷新端点不属于当前接口面：POST 恒返回 404（守护接口面不回归）。"""
    resp = await client.post("/v1/stats/daily/refresh", headers=HEADERS)
    assert resp.status_code == 404


# ── 按日成果数 artifact_count（并入 /daily 与 /overview 的模块条目）──


_ARTIFACT = {
    "storage_kind": "s3",
    "storage_key": "design-workspace/sid/0/index.html",
    "filename": "index.html",
    "file_size_bytes": 1024,
}


async def _add_conv_with_turns(
    db,
    session_type: SessionType,
    turns: list[dict],
    *,
    started_at: datetime | None = None,
) -> None:
    """建一个会话及若干轮次；turns 元素形如 ``{"turn_index", "artifacts"}``。

    ``artifacts`` 形态（生产语义见 supervisor._prune_artifact_turns /
    _register_artifacts）：
    - dict 且 storage_key 有值 → 现役产物（可预览/下载）；
    - dict 且 storage_key 为 None → 已裁剪 stub（元数据保留，计入成果数）；
    - None → 从未生成（落库为 JSON "null"，不计入成果数）。
    """
    conv = Conversation(id=uuid.uuid4(), session_type=session_type)
    db.add(conv)
    await db.flush()
    for t in turns:
        db.add(
            ConversationTurn(
                id=uuid.uuid4(),
                conversation_id=conv.id,
                turn_index=t["turn_index"],
                prompt="生成一个成果",
                started_at=started_at or _at(today_in_tz()),
                artifacts=t["artifacts"],
            )
        )
    await db.commit()


async def test_daily_artifact_ui_counts_every_round(client, db_session):
    """UI（retain=10）每轮产物都保留：当天 3 轮产物 → artifact_count 计 3。"""
    await _add_conv_with_turns(
        db_session,
        SessionType.DESIGN_TASTE_FRONTEND,
        [
            {"turn_index": i, "artifacts": {**_ARTIFACT, "storage_key": f"k{i}"}}
            for i in range(3)
        ],
    )
    data = await _daily(client, days=1)
    assert _daily_by_key(data["daily"][-1], "ui")["artifact_count"] == 3
    assert _daily_by_key(data["daily"][-1], "video")["artifact_count"] == 0
    assert data["daily"][-1]["totals"]["artifact_count"] == 3
    # 区间总数 = 逐日之和（成果数可加）
    assert next(
        m for m in data["totals"]["by_module"] if m["key"] == "ui"
    )["artifact_count"] == 3


async def test_daily_artifact_video_counts_every_round(client, db_session):
    """视频（retain=1）：旧轮产物被裁剪为 stub（仅清 storage_key、元数据
    保留），artifacts 仍非空 —— 每个曾生成产物的轮次都计数。"""
    # 会话 A：turn 0 已被裁剪（stub）→ 计 1；turn 1 是现役产物 → 计 1
    await _add_conv_with_turns(
        db_session,
        SessionType.HYPERFRAMES,
        [
            {"turn_index": 0, "artifacts": {**_ARTIFACT, "storage_key": None}},
            {"turn_index": 1, "artifacts": {**_ARTIFACT, "storage_key": "ka1"}},
        ],
    )
    # 会话 B：仅一轮产物 → 计 1
    await _add_conv_with_turns(
        db_session,
        SessionType.HYPERFRAMES,
        [{"turn_index": 0, "artifacts": {**_ARTIFACT, "storage_key": "kb0"}}],
    )
    data = await _daily(client, days=1)
    assert _daily_by_key(data["daily"][-1], "video")["artifact_count"] == 3
    assert data["daily"][-1]["totals"]["artifact_count"] == 3


async def test_daily_artifact_no_artifact_turn_not_counted(client, db_session):
    """从未生成过产物的轮次（生成失败 / 未登记）不计入成果数。

    ⚠️ 未登记的 artifacts=None 落库为 JSON ``null``（非 SQL NULL），
    本用例恰好固化该语义：JSON null 行 MUST NOT 被计数。
    """
    await _add_conv_with_turns(
        db_session,
        SessionType.DESIGN_TASTE_FRONTEND,
        [{"turn_index": 0, "artifacts": None}],
    )
    data = await _daily(client, days=1)
    assert _daily_by_key(data["daily"][-1], "ui")["artifact_count"] == 0
    assert data["daily"][-1]["totals"]["artifact_count"] == 0


async def test_daily_artifact_counts_by_day(client, db_session):
    """成果按轮次 ``started_at`` 归日：昨天与今天的产物各归各日。"""
    today = today_in_tz()
    yesterday = today - timedelta(days=1)
    await _add_conv_with_turns(
        db_session,
        SessionType.DESIGN_TASTE_FRONTEND,
        [{"turn_index": 0, "artifacts": _ARTIFACT}],
        started_at=_at(yesterday),
    )
    await _add_conv_with_turns(
        db_session,
        SessionType.HYPERFRAMES,
        [{"turn_index": 0, "artifacts": _ARTIFACT}],
        started_at=_at(today),
    )

    data = await _daily(client, days=2)
    day2, day1 = data["daily"]  # 降序：今天、昨天
    assert day1["date"] == yesterday.isoformat()
    assert _daily_by_key(day1, "ui")["artifact_count"] == 1
    assert _daily_by_key(day1, "video")["artifact_count"] == 0
    assert day2["date"] == today.isoformat()
    assert _daily_by_key(day2, "ui")["artifact_count"] == 0
    assert _daily_by_key(day2, "video")["artifact_count"] == 1
    # 区间汇总为跨天累计（可加）
    assert next(
        m for m in data["totals"]["by_module"] if m["key"] == "ui"
    )["artifact_count"] == 1
    assert next(
        m for m in data["totals"]["by_module"] if m["key"] == "video"
    )["artifact_count"] == 1


async def test_overview_artifact_counts_accumulated(client, db_session):
    """/overview 的 artifact_count 为累计口径：与 /daily 同数据源、不同窗口。"""
    today = today_in_tz()
    await _add_conv_with_turns(
        db_session,
        SessionType.DESIGN_TASTE_FRONTEND,
        [
            {"turn_index": i, "artifacts": {**_ARTIFACT, "storage_key": f"k{i}"}}
            for i in range(2)
        ],
    )
    await _add_conv_with_turns(
        db_session,
        SessionType.HYPERFRAMES,
        [
            # 视频旧轮已被裁剪为 stub（仅清 storage_key）→ 仍计数
            {"turn_index": 0, "artifacts": {**_ARTIFACT, "storage_key": None}},
            {"turn_index": 1, "artifacts": _ARTIFACT},
        ],
        started_at=_at(today - timedelta(days=1)),
    )

    data = await _overview(client)
    assert _by_key(data, "ui")["artifact_count"] == 2
    assert _by_key(data, "video")["artifact_count"] == 2
    assert data["totals"]["artifact_count"] == 4


# ── 逐日按用户下钻 by_user（仅会话侧：会话/轮次/成果）───────────


async def _add_user_activity(
    db,
    session_type: SessionType,
    login_name: str,
    user_name: str,
    *,
    day: date,
    artifacts: list[dict | None],
) -> None:
    """建一个带 login_name/user_name 的会话 + 若干轮次（均归到 day）。

    会话 created_at 与轮次 started_at 都落在 day，使 session_count /
    turn_count / artifact_count 与用户下钻同日可见。artifacts 元素形态
    同 _add_conv_with_turns。
    """
    conv = Conversation(
        id=uuid.uuid4(),
        session_type=session_type,
        login_name=login_name,
        user_name=user_name,
        turn_count=len(artifacts),
        created_at=_at(day),
    )
    db.add(conv)
    await db.flush()
    for i, art in enumerate(artifacts):
        db.add(
            ConversationTurn(
                id=uuid.uuid4(),
                conversation_id=conv.id,
                turn_index=i,
                prompt="生成一个成果",
                started_at=_at(day),
                artifacts=art,
            )
        )
    await db.commit()


async def test_daily_by_user_conversation_side_breakdown(client, db_session):
    """daily[].by_user：逐用户下钻，仅会话侧三项（会话/轮次/成果），可分模块。

    点击侧（access_count/active_user_count）不落 login_name，MUST NOT 出现在
    by_user；同一用户跨模块汇总 + 分模块明细同时给出。
    """
    today = today_in_tz()
    # alice: UI 两轮（1 有产物）+ 视频 1 轮（有产物）
    await _add_user_activity(
        db_session,
        SessionType.DESIGN_TASTE_FRONTEND,
        "alice",
        "Alice Zhang",
        day=today,
        artifacts=[{**_ARTIFACT, "storage_key": "a-ui-0"}, None],
    )
    await _add_user_activity(
        db_session,
        SessionType.HYPERFRAMES,
        "alice",
        "Alice Zhang",
        day=today,
        artifacts=[{**_ARTIFACT, "storage_key": "a-video-0"}],
    )
    # bob: UI 1 轮，无产物
    await _add_user_activity(
        db_session,
        SessionType.DESIGN_TASTE_FRONTEND,
        "bob",
        "Bob Li",
        day=today,
        artifacts=[None],
    )
    # alice 点击进入（点击侧）—— MUST NOT 进入 by_user
    await _record_access_at(
        db_session, "design-taste-frontend", "alice", _at(today), count=3
    )

    day = (await _daily(client, days=1))["daily"][0]
    by_user = day["by_user"]
    # 两位用户：alice 活动量更大排前，bob 次之
    assert [u["login_name"] for u in by_user] == ["alice", "bob"]

    alice = by_user[0]
    assert alice["user_name"] == "Alice Zhang"
    # 跨模块汇总：会话 2（UI + 视频）、轮次 3、成果 2
    assert alice["session_count"] == 2
    assert alice["turn_count"] == 3
    assert alice["artifact_count"] == 2
    # 分模块明细按白名单顺序（UI → 视频；未触达 drawio 不出现）
    mods = alice["by_module"]
    assert [m["session_type"] for m in mods] == [
        "design-taste-frontend",
        "hyperframes",
    ]
    ui = next(m for m in mods if m["session_type"] == "design-taste-frontend")
    assert (
        ui["key"],
        ui["session_count"],
        ui["turn_count"],
        ui["artifact_count"],
    ) == ("ui", 1, 2, 1)
    video = next(m for m in mods if m["session_type"] == "hyperframes")
    assert (
        video["key"],
        video["session_count"],
        video["turn_count"],
        video["artifact_count"],
    ) == ("video", 1, 1, 1)
    # by_user 只含会话侧：MUST NOT 下发访问 / 活跃字段
    assert "access_count" not in alice
    assert "active_user_count" not in alice

    bob = by_user[1]
    assert bob["user_name"] == "Bob Li"
    assert (bob["session_count"], bob["turn_count"], bob["artifact_count"]) == (1, 1, 0)


async def test_daily_by_user_empty_login_name_excluded(client, db_session):
    """空 login_name 的会话/轮次计入模块总量，但不进 by_user 下钻。"""
    today = today_in_tz()
    await _add_user_activity(
        db_session,
        SessionType.DESIGN_TASTE_FRONTEND,
        "",  # 空登录名
        "",
        day=today,
        artifacts=[{**_ARTIFACT, "storage_key": "x"}],
    )
    day = (await _daily(client, days=1))["daily"][0]
    assert day["by_user"] == []
    # 但模块总量仍计到（会话/轮次/成果各 1）
    ui = _daily_by_key(day, "ui")
    assert (ui["session_count"], ui["turn_count"], ui["artifact_count"]) == (1, 1, 1)
    assert ui["actual_user_count"] == 0  # 空名不计实际量


async def test_daily_by_user_per_day_bucketing(client, db_session):
    """by_user 按各自时间戳归日：昨天的 alice 不出现在今天的明细里。"""
    today = today_in_tz()
    yesterday = today - timedelta(days=1)
    await _add_user_activity(
        db_session,
        SessionType.DESIGN_TASTE_FRONTEND,
        "alice",
        "Alice",
        day=yesterday,
        artifacts=[{**_ARTIFACT, "storage_key": "y"}],
    )
    await _add_user_activity(
        db_session,
        SessionType.HYPERFRAMES,
        "bob",
        "Bob",
        day=today,
        artifacts=[{**_ARTIFACT, "storage_key": "t"}],
    )
    data = await _daily(client, days=2)
    day_today, day_yest = data["daily"]  # 降序：今天、昨天
    assert day_today["date"] == today.isoformat()
    assert [u["login_name"] for u in day_today["by_user"]] == ["bob"]
    assert day_yest["date"] == yesterday.isoformat()
    assert [u["login_name"] for u in day_yest["by_user"]] == ["alice"]
