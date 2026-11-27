"""正在生成的会话：GET /v1/sessions/generating 与 supervisor 的忙碌会话枚举。

通知中心的呼吸红点靠这份数据跨页签 / 跨设备 —— 本地 ``turnActive`` 只存在于
发起轮次的那个页签内存里，换个页签就看不到别人在跑。

覆盖：
- 静态路由未被 ``/{sid}`` 吞掉（被吞会 422 而非 200）；
- 无生成时返回空列表；
- 只返回本登录名下的会话（严格隔离，不泄露他人）；
- ``is_live`` 与 ``busy`` 必须同时满足才算「正在生成」；
- ``has_generating_session_for_login`` 与 ``busy_sessions_for_login`` 同源。
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

from app.db.models import Conversation, SessionType
from app.session.supervisor import SessionSupervisor, get_supervisor

HEADERS = {"X-User-Login-Name": "test-user"}


def _stub(
    sid: uuid.UUID,
    login_name: str,
    *,
    busy: bool = True,
    live: bool = True,
) -> SimpleNamespace:
    """替身 LiveSession：只提供枚举时用到的四个成员。"""
    return SimpleNamespace(
        sid=sid,
        login_name=login_name,
        busy=busy,
        is_live=lambda: live,
        session_type=SessionType.DESIGN_TASTE_FRONTEND,
    )


def _bare_supervisor(stubs: list[SimpleNamespace]) -> SessionSupervisor:
    """不跑 __init__ 的 supervisor：测试只验证枚举逻辑，不需要真实会话池。"""
    sup = object.__new__(SessionSupervisor)
    sup._sessions = {s.sid: s for s in stubs}
    return sup


def test_busy_sessions_filter_by_login_and_state() -> None:
    busy_alice = _stub(uuid.uuid4(), "alice")
    idle_alice = _stub(uuid.uuid4(), "alice", busy=False)
    dead_alice = _stub(uuid.uuid4(), "alice", live=False)
    busy_bob = _stub(uuid.uuid4(), "bob")
    sup = _bare_supervisor([busy_alice, idle_alice, dead_alice, busy_bob])

    # 同一登录名下只有「live 且 busy」的那个算正在生成
    assert [s.sid for s in sup.busy_sessions_for_login("alice")] == [busy_alice.sid]
    # 隔离：把 alice 的会话换成别人的登录名，就查不到
    assert sup.busy_sessions_for_login("carol") == []

    # 布尔判定与列表同源，不会出现「红点亮着但列表为空」的分歧
    assert sup.has_generating_session_for_login("alice") is True
    assert sup.has_generating_session_for_login("carol") is False
    sup._sessions.clear()
    assert sup.has_generating_session_for_login("alice") is False


async def test_generating_endpoint_empty(client) -> None:
    """无生成时返回空列表；200 而非 422 说明静态路由没被 /{sid} 吞掉。"""
    resp = await client.get(
        "/v1/sessions/generating",
        headers={"X-User-Login-Name": "user-with-no-session"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"items": []}


async def test_generating_endpoint_lists_only_own_sessions(client, db_session) -> None:
    mine = uuid.uuid4()
    others = uuid.uuid4()
    db_session.add(
        Conversation(
            id=mine,
            session_type=SessionType.DESIGN_TASTE_FRONTEND,
            login_name="test-user",
            title="改名后的标题",
            turn_count=1,
        )
    )
    db_session.add(
        Conversation(
            id=others,
            session_type=SessionType.DESIGN_TASTE_FRONTEND,
            login_name="intruder",
            turn_count=1,
        )
    )
    await db_session.commit()

    sup = get_supervisor()
    sup._sessions[mine] = _stub(mine, "test-user")
    sup._sessions[others] = _stub(others, "intruder")
    try:
        resp = await client.get("/v1/sessions/generating", headers=HEADERS)
        assert resp.status_code == 200, resp.text
        items = resp.json()["items"]
        # 只有本人的那一个；他人的虽在同进程、同样 busy，也不返回
        assert [i["session_id"] for i in items] == [str(mine)]
        assert items[0]["session_type"] == SessionType.DESIGN_TASTE_FRONTEND.value
        assert items[0]["title"] == "改名后的标题"
    finally:
        sup._sessions.pop(mine, None)
        sup._sessions.pop(others, None)
