"""分模块使用统计（add-module-usage-stats）的测试用例。

覆盖 spec `module-usage-stats` 的核心验收点：
- 初始三模块零值；
- 埋点后 access_count 递增（累计，不按用户去重）；
- 创建 Session 后 session_count 递增；
- 多轮对话后 turn_count 递增；
- **软删除 Session 后 session_count / turn_count 不减少**（不过滤 deleted）；
- 三个模块各自独立统计；
- 非法 session_type 422、身份头缺失 401。
"""

from __future__ import annotations

import uuid

from sqlalchemy import select

from app.models import Conversation, ModuleAccessLog, SessionType

HEADERS = {"X-User-Login-Name": "test-user"}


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


async def test_overview_initial_zero(client):
    data = await _overview(client)
    assert len(data["modules"]) == 3
    for key in ("ui", "drawio", "video"):
        item = _by_key(data, key)
        assert (item["access_count"], item["session_count"], item["turn_count"]) == (0, 0, 0)
    assert data["totals"] == {"access_count": 0, "session_count": 0, "turn_count": 0}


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
    assert data_after["totals"] == {"access_count": 0, "session_count": 2, "turn_count": 5}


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
    assert data["totals"] == {"access_count": 4, "session_count": 2, "turn_count": 7}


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
