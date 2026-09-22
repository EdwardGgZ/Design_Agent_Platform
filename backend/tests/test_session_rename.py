"""会话重命名（``PATCH /v1/sessions/{sid}``）的测试用例。

覆盖点：
- 重命名成功：标题落库，详情 / 列表均回显自定义标题；
- 标题优先级：自定义标题优先于首轮 prompt 派生标题；
- 未重命名会话仍回退首轮 prompt（截断 80 字符），0 轮会话为 null；
- 空标题（去空白后为空）→ 清除自定义标题，回退首轮 prompt；
- 归属隔离：他人会话 404（不泄露存在性）；
- 只读会话（closed）与已软删除会话均可重命名 —— 纯元数据更新不受生命周期限制；
- 入参校验：`title` 缺省 / 超 100 字符 → 422；身份头缺失 → 401。
"""

from __future__ import annotations

import uuid

from app.db.models import Conversation, ConversationTurn, SessionStatus, SessionType

HEADERS = {"X-User-Login-Name": "test-user"}
OTHER_HEADERS = {"X-User-Login-Name": "other-user"}

SESSION_TYPE = SessionType.DESIGN_TASTE_FRONTEND


async def _add_conversation(
    db,
    *,
    login_name: str = "test-user",
    status: SessionStatus = SessionStatus.LIVE,
    deleted: bool = False,
    prompt: str | None = None,
) -> uuid.UUID:
    """建一个会话（可选首轮 prompt），返回会话 ID。"""
    conv = Conversation(
        id=uuid.uuid4(),
        session_type=SESSION_TYPE,
        status=status,
        login_name=login_name,
        deleted=deleted,
    )
    db.add(conv)
    await db.flush()
    if prompt is not None:
        db.add(
            ConversationTurn(
                id=uuid.uuid4(),
                conversation_id=conv.id,
                turn_index=0,
                prompt=prompt,
            )
        )
    await db.commit()
    return conv.id


async def _list_title(client, sid: uuid.UUID) -> str | None:
    """取列表接口中该会话的 title（顺带验证列表接口回显口径）。"""
    resp = await client.get("/v1/sessions", headers=HEADERS)
    assert resp.status_code == 200
    item = next(i for i in resp.json()["items"] if i["session_id"] == str(sid))
    return item["title"]


# ── 重命名主流程 ────────────────────────────────────────────────────


async def test_rename_persists_and_echoes_in_detail_and_list(client, db_session):
    sid = await _add_conversation(db_session, prompt="帮我生成一个首页")

    resp = await client.patch(
        f"/v1/sessions/{sid}", json={"title": "首页改版方案"}, headers=HEADERS
    )
    assert resp.status_code == 200
    assert resp.json()["title"] == "首页改版方案"

    detail = await client.get(f"/v1/sessions/{sid}", headers=HEADERS)
    assert detail.status_code == 200
    assert detail.json()["title"] == "首页改版方案"

    # 自定义标题优先于首轮 prompt 派生标题
    assert await _list_title(client, sid) == "首页改版方案"


async def test_rename_trims_surrounding_whitespace(client, db_session):
    sid = await _add_conversation(db_session)

    resp = await client.patch(
        f"/v1/sessions/{sid}", json={"title": "  带空白的标题  "}, headers=HEADERS
    )
    assert resp.status_code == 200
    assert resp.json()["title"] == "带空白的标题"


async def test_rename_clears_title_and_falls_back_to_prompt(client, db_session):
    sid = await _add_conversation(db_session, prompt="原始诉求")
    await client.patch(f"/v1/sessions/{sid}", json={"title": "临时标题"}, headers=HEADERS)

    # 空串 = 清除自定义标题（回退首轮 prompt）
    resp = await client.patch(f"/v1/sessions/{sid}", json={"title": "   "}, headers=HEADERS)
    assert resp.status_code == 200
    assert resp.json()["title"] is None
    assert await _list_title(client, sid) == "原始诉求"


# ── 标题来源与回退 ──────────────────────────────────────────────────


async def test_list_falls_back_to_first_prompt_truncated(client, db_session):
    long_prompt = "很长的诉求" * 30  # > 80 字符
    sid = await _add_conversation(db_session, prompt=long_prompt)

    assert await _list_title(client, sid) == long_prompt[:80]


async def test_list_title_is_null_without_prompt_or_custom_title(client, db_session):
    sid = await _add_conversation(db_session)

    assert await _list_title(client, sid) is None


# ── 权限 / 生命周期边界 ────────────────────────────────────────────


async def test_rename_other_users_session_returns_404(client, db_session):
    sid = await _add_conversation(db_session, login_name="other-user")

    resp = await client.patch(
        f"/v1/sessions/{sid}", json={"title": "越权改名"}, headers=HEADERS
    )
    assert resp.status_code == 404


async def test_rename_read_only_sessions_allowed(client, db_session):
    """closed（列表内只读可见）与已软删除（按 id 直访）会话仍可整理标题。

    重命名是纯元数据更新，与「可否对话」的生命周期判定解耦 —— 若在此加
    live 校验，历史列表里的旧会话将永远无法改名。
    """
    closed_sid = await _add_conversation(db_session, status=SessionStatus.CLOSED)
    deleted_sid = await _add_conversation(db_session, deleted=True)

    for sid, title in ((closed_sid, "已关闭会话"), (deleted_sid, "已删除会话")):
        resp = await client.patch(f"/v1/sessions/{sid}", json={"title": title}, headers=HEADERS)
        assert resp.status_code == 200
        assert resp.json()["title"] == title


# ── 入参校验 ───────────────────────────────────────────────────────


async def test_rename_requires_title_field(client, db_session):
    sid = await _add_conversation(db_session)

    assert (await client.patch(f"/v1/sessions/{sid}", json={}, headers=HEADERS)).status_code == 422


async def test_rename_rejects_overlong_title(client, db_session):
    sid = await _add_conversation(db_session)

    resp = await client.patch(
        f"/v1/sessions/{sid}", json={"title": "x" * 101}, headers=HEADERS
    )
    assert resp.status_code == 422


async def test_rename_requires_identity_header(client, db_session):
    sid = await _add_conversation(db_session)

    resp = await client.patch(f"/v1/sessions/{sid}", json={"title": "无身份"})
    assert resp.status_code == 401
