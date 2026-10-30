"""CAS 终态迁移守卫单测（真实 PostgreSQL 测试库，容器内执行）。

覆盖 fix-interrupted-overwrite-completed：

- ``decide_interrupted_finalize_action`` 纯函数分支；
- ``_finalize_turn`` 条件更新：CAS 胜出/让位、索引与产物只执行一次，
  且不出现绕过 ``WHERE status='running'`` 的无条件终态 UPDATE（autoflush 抢跑）；
- ``_finalize_interrupted_turn``：DB 已 COMPLETED 不伪中断、内存终态回写、
  RUNNING 覆盖为 INTERRUPTED 且登记产物（中断先赢不丢下载入口）。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.dml import Update

from app.db.models import (
    Conversation,
    ConversationTurn,
    SessionStatus,
    SessionType,
    TurnStatus,
)
from app.session.live_session import LiveSession
from app.session.supervisor import SessionSupervisor
from app.session.turn import decide_interrupted_finalize_action


def make_live(turn: ConversationTurn | None) -> LiveSession:
    live = LiveSession(
        sid=uuid.uuid4(),
        login_name="cas-test",
        cwd=Path("/tmp"),
        session_id="cas-test",
        session_type=SessionType.DESIGN_TASTE_FRONTEND,
        permission_policy="full_auto",
        extra_args=[],
        epoch=1,
    )
    live._current_turn = turn
    return live


async def make_turn(db: AsyncSession, status: TurnStatus = TurnStatus.RUNNING):
    conv = Conversation(
        id=uuid.uuid4(),
        session_id="cas-test",
        status=SessionStatus.LIVE,
        session_type=SessionType.DESIGN_TASTE_FRONTEND,
        login_name="cas-test",
        turn_count=1,
    )
    db.add(conv)
    await db.flush()
    turn = ConversationTurn(
        id=uuid.uuid4(),
        conversation_id=conv.id,
        turn_index=0,
        prompt="测试轮次",
        status=status,
    )
    db.add(turn)
    await db.commit()
    return conv, turn


@pytest.fixture
def sup(monkeypatch):
    """屏蔽容器/MinIO 相关后处理，只保留可断言的登记副作用。"""
    supervisor = SessionSupervisor()

    async def fake_register(live, turn, db):
        turn.artifacts = {
            "storage_kind": "minio",
            "storage_key": f"cas/{turn.id}/page.html",
            "filename": "page.html",
            "file_size_bytes": 123,
        }
        return True

    async def fake_prune(live, db):
        return None

    async def fake_log_event(*args, **kwargs):
        return None

    monkeypatch.setattr(supervisor, "_register_artifacts", fake_register)
    monkeypatch.setattr(supervisor, "_prune_artifact_turns", fake_prune)
    from app.session import logs as log_stream

    monkeypatch.setattr(log_stream, "log_event", fake_log_event)
    return supervisor


def redirect_session_local(db_session: AsyncSession, monkeypatch) -> None:
    """把 ``app.db.SessionLocal`` 指向同一测试库的新 AsyncEngine。

    ``_finalize_interrupted_turn`` 自己开 session（生产代码如此），不重定向
    会连到主库 dap，测试库里根本没有这行数据。``get_bind()`` 在
    AsyncSession 上拿到的是同步 Engine，不能直接给 async_sessionmaker，
    所以用同一个 URL 重建异步引擎。
    """
    from app import db as app_db
    from sqlalchemy.ext.asyncio import create_async_engine

    url = db_session.get_bind().url
    engine = create_async_engine(url)
    monkeypatch.setattr(
        app_db,
        "SessionLocal",
        async_sessionmaker(bind=engine, expire_on_commit=False),
    )


# ── 纯函数裁决 ────────────────────────────────────────────────────────


def test_decide_action_db_terminal_skips() -> None:
    now = datetime.now(timezone.utc)
    for db_status in (
        TurnStatus.COMPLETED,
        TurnStatus.FAILED,
        TurnStatus.INTERRUPTED,
    ):
        assert decide_interrupted_finalize_action(
            TurnStatus.RUNNING, db_status, None
        ) == "skip"
        assert decide_interrupted_finalize_action(
            TurnStatus.COMPLETED, db_status, now
        ) == "skip"


def test_decide_action_running_overwrites() -> None:
    assert decide_interrupted_finalize_action(
        TurnStatus.RUNNING, TurnStatus.RUNNING, None
    ) == "overwrite"
    assert decide_interrupted_finalize_action(
        None, TurnStatus.RUNNING, None
    ) == "overwrite"


def test_decide_action_memory_terminal_reconciles() -> None:
    now = datetime.now(timezone.utc)
    assert decide_interrupted_finalize_action(
        TurnStatus.COMPLETED, TurnStatus.RUNNING, now
    ) == "reconcile"
    assert decide_interrupted_finalize_action(
        TurnStatus.FAILED, TurnStatus.RUNNING, now
    ) == "reconcile"


# ── _finalize_turn CAS ───────────────────────────────────────────────


async def test_finalize_turn_cas_wins_once(sup, db_session: AsyncSession) -> None:
    _conv, turn = await make_turn(db_session)
    live = make_live(turn)
    live._turn_index = 0

    first = await sup._finalize_turn(
        live, turn, db_session, TurnStatus.COMPLETED, None
    )
    assert first.rowcount == 1
    assert first.status is TurnStatus.COMPLETED
    assert first.has_artifact is True
    assert live._turn_index == 1
    assert live._turn_finalized is True

    # 第二次调用必须让位：不叠加索引、不改状态。
    second = await sup._finalize_turn(
        live, turn, db_session, TurnStatus.INTERRUPTED, None
    )
    assert second.rowcount == 0
    assert second.status is TurnStatus.COMPLETED
    assert live._turn_index == 1

    stored = (
        await db_session.execute(
            select(ConversationTurn).where(ConversationTurn.id == turn.id)
        )
    ).scalar_one()
    assert stored.status is TurnStatus.COMPLETED
    assert stored.finished_at is not None


async def test_finalize_turn_loses_to_interrupted(sup, db_session: AsyncSession) -> None:
    """中断先赢（DB 已 INTERRUPTED）时，完成写入不得反向覆盖。"""
    _conv, turn = await make_turn(db_session, status=TurnStatus.INTERRUPTED)
    live = make_live(turn)
    live._turn_index = 0
    live._turn_finalized = False

    result = await sup._finalize_turn(
        live, turn, db_session, TurnStatus.COMPLETED, None
    )
    assert result.rowcount == 0
    assert result.status is TurnStatus.INTERRUPTED
    assert live._turn_index == 0

    stored = (
        await db_session.execute(
            select(ConversationTurn).where(ConversationTurn.id == turn.id)
        )
    ).scalar_one()
    assert stored.status is TurnStatus.INTERRUPTED


async def test_finalize_turn_has_no_unconditional_update(
    sup, db_session: AsyncSession, monkeypatch
) -> None:
    """禁止 ORM autoflush 抢跑：终态 UPDATE 必须带 status='running' 条件。"""
    _conv, turn = await make_turn(db_session)
    live = make_live(turn)
    live._turn_index = 0

    captured: list[str] = []
    original_execute = db_session.execute

    async def spy_execute(statement, *args, **kwargs):
        if isinstance(statement, Update):
            captured.append(str(statement))
        return await original_execute(statement, *args, **kwargs)

    monkeypatch.setattr(db_session, "execute", spy_execute)

    result = await sup._finalize_turn(
        live, turn, db_session, TurnStatus.COMPLETED, None
    )
    assert result.rowcount == 1

    turn_updates = [sql for sql in captured if "conversation_turns" in sql]
    assert turn_updates, "应至少发出一条轮次终态 UPDATE"
    for sql in turn_updates:
        assert "conversation_turns.status = " in sql.split("WHERE", 1)[-1], (
            f"终态 UPDATE 缺少 status 条件，可能被无条件覆盖：{sql}"
        )


# ── _finalize_interrupted_turn CAS ───────────────────────────────────


async def test_finalize_interrupted_skips_completed(
    sup, db_session: AsyncSession, monkeypatch
) -> None:
    """DB 已 COMPLETED：中断收尾不得伪造成 INTERRUPTED。"""
    redirect_session_local(db_session, monkeypatch)
    _conv, turn = await make_turn(db_session, status=TurnStatus.COMPLETED)
    # 先脱离 session 再改内存状态：attached 对象上的赋值会被 autoflush
    # 无条件写回 DB，既污染断言也正好复现我们要禁止的抢跑。
    db_session.expunge(turn)
    turn.status = TurnStatus.RUNNING  # 内存仍 RUNNING（守卫已放行的窄窗口）
    live = make_live(turn)
    live._turn_index = 0
    live._interrupting = True
    live._interrupt_reset_pending = True

    await sup._finalize_interrupted_turn(live)

    assert live._interrupting is False
    assert live._interrupt_reset_pending is False
    assert live._turn_index == 0
    turn_id = turn.id
    db_session.expire_all()
    stored = (
        await db_session.execute(
            select(ConversationTurn).where(ConversationTurn.id == turn_id)
        )
    ).scalar_one()
    assert stored.status is TurnStatus.COMPLETED


async def test_finalize_interrupted_overwrites_and_registers_artifact(
    sup, db_session: AsyncSession, monkeypatch
) -> None:
    """RUNNING 中切走：覆盖 INTERRUPTED 且产物登记不丢（下载入口保留）。"""
    redirect_session_local(db_session, monkeypatch)
    _conv, turn = await make_turn(db_session)
    live = make_live(turn)
    live._turn_index = 0
    live._interrupting = True
    live._assistant_buf = ["部分回答"]

    await sup._finalize_interrupted_turn(live)

    assert live._turn_index == 1
    assert live._turn_finalized is True
    assert live._current_turn is None
    turn_id = turn.id
    db_session.expire_all()
    stored = (
        await db_session.execute(
            select(ConversationTurn).where(ConversationTurn.id == turn_id)
        )
    ).scalar_one()
    assert stored.status is TurnStatus.INTERRUPTED
    assert stored.assistant_text == "部分回答"
    assert stored.artifacts and stored.artifacts.get("filename") == "page.html"

    # 再次中断收尾：DB 已终态 → skip，不重复登记、不叠加索引。
    live2 = make_live(stored)
    live2._turn_index = 1
    await sup._finalize_interrupted_turn(live2)
    assert live2._turn_index == 1


async def test_finalize_interrupted_reconciles_memory_terminal(
    sup, db_session: AsyncSession, monkeypatch
) -> None:
    """内存 COMPLETED 但 DB 卡 RUNNING：回写内存终态，不残留 RUNNING。"""
    redirect_session_local(db_session, monkeypatch)
    _conv, turn = await make_turn(db_session)
    db_session.expunge(turn)
    finished = datetime.now(timezone.utc)
    turn.status = TurnStatus.COMPLETED
    turn.finished_at = finished
    turn.assistant_text = "完整回答"
    live = make_live(turn)
    live._turn_index = 0
    live._interrupting = True

    await sup._finalize_interrupted_turn(live)

    assert live._turn_index == 1
    turn_id = turn.id
    db_session.expire_all()
    stored = (
        await db_session.execute(
            select(ConversationTurn).where(ConversationTurn.id == turn_id)
        )
    ).scalar_one()
    assert stored.status is TurnStatus.COMPLETED
    assert stored.assistant_text == "完整回答"
