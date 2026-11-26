"""轮次行归属（line_complete）与 adapter 生命周期的回归测试。

覆盖点：
- ``_submit_oh_line``：track=True 时登记 pending/seq，写入失败回滚；
- ``_await_line_complete``：complete / eof / tearing_down / timeout 四态；
  空回复催答前必须先消费失败行自己的 line_complete（P0-A）；
- 陈旧 line_complete 只计数、不结束当前轮（无 pending 行）；
- ``_finalize_turn`` 幂等：teardown / GeneratorExit / 错误分支并发收尾时，
  同一轮只推进一次 ``_turn_index``。

说明：完整 ``stream_turn`` 事件泵依赖 supervisor / pool / DB，仍由集成环境
覆盖；这里锁住可独立驱动的行状态与终态化语义。
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

from sqlalchemy import select

from app.core.protocol import BackendEvent
from app.db.models import (
    Conversation,
    ConversationTurn,
    SessionStatus,
    SessionType,
    TurnStatus,
)
from app.session.lifecycle import SessionState
from app.session.live_session import LiveSession
from app.session.supervisor import SessionSupervisor
from app.session.turn import TurnHandler

import app.session.turn as turn_module


_OH_EMPTY_RAW = (
    "Model returned an empty assistant message. "
    "The turn was ignored to keep the session healthy."
)


class _FakeAdapter:
    """最小 adapter：事件队列 + 提交记录。"""

    def __init__(self) -> None:
        self.events: asyncio.Queue = asyncio.Queue()
        self.submitted: list[str] = []
        self.stopped = False

    async def submit_line(self, line: str, images=None) -> None:
        self.submitted.append(line)

    async def stop(self) -> None:
        self.stopped = True


class _ScriptedAdapter(_FakeAdapter):
    """按提交内容回放事件脚本（模拟 oh 的 line 响应）。"""

    def __init__(self, script: dict[str, list[BackendEvent | None]]) -> None:
        super().__init__()
        self._script = script

    async def submit_line(self, line: str, images=None) -> None:
        await super().submit_line(line)
        for event in self._script.get(line, []):
            await self.events.put(event)


class _AutoReplyAdapter(_FakeAdapter):
    """每次提交都回一段文本 + line_complete（用于验证恢复上下文合并）。"""

    async def submit_line(self, line: str, images=None) -> None:
        await super().submit_line(line)
        await self.events.put(BackendEvent(type="assistant_delta", message="收到"))
        await self.events.put(BackendEvent(type="line_complete"))


def _live() -> LiveSession:
    return LiveSession(
        sid=uuid.uuid4(),
        login_name="tester",
        cwd=Path("/tmp"),
        session_id="sess-line",
        session_type="design-workspace",
        permission_policy="default",
        extra_args=[],
        epoch=1,
    )


def _handler() -> TurnHandler:
    return TurnHandler()


async def _noop_log(*_args, **_kwargs) -> None:
    return None


def test_line_state_defaults() -> None:
    live = _live()
    assert live._line_pending is False
    assert live._line_kind is None
    assert live._line_seq == 0
    assert live._stale_line_completes == 0
    assert live._turn_task is None
    assert live._tearing_down is False
    assert live._turn_finalizing is False
    assert live._turn_finalized is False


async def test_submit_oh_line_tracks_and_rolls_back(monkeypatch) -> None:
    monkeypatch.setattr(turn_module.log_stream, "log_event", _noop_log)
    live = _live()
    adapter = _FakeAdapter()
    live.adapter = adapter  # type: ignore[assignment]
    handler = _handler()

    await handler._submit_oh_line(live, "继续", kind="user")
    assert adapter.submitted == ["继续"]
    assert live._line_pending is True
    assert live._line_kind == "user"
    assert live._line_seq == 1

    # 内部命令不占用用户行状态
    await handler._submit_oh_line(live, "/permissions set default", kind="command", track=False)
    assert live._line_pending is True
    assert live._line_seq == 1

    # 写入失败：pending 回滚
    class _BrokenAdapter(_FakeAdapter):
        async def submit_line(self, line: str, images=None) -> None:
            raise ConnectionError("bridge closed")

    live.adapter = _BrokenAdapter()  # type: ignore[assignment]
    try:
        await handler._submit_oh_line(live, "继续", kind="user")
    except ConnectionError:
        pass
    else:  # pragma: no cover - 必须抛出
        raise AssertionError("submit_line 失败必须向上抛")
    assert live._line_pending is False
    assert live._line_kind is None


async def test_submit_oh_line_without_adapter_raises() -> None:
    live = _live()
    live.adapter = None
    try:
        await _handler()._submit_oh_line(live, "继续", kind="user")
    except Exception as exc:
        assert type(exc).__name__ == "SessionNotFound"
    else:  # pragma: no cover
        raise AssertionError("adapter 为 None 时必须拒绝提交")


async def test_await_line_complete_consumes_failed_line(monkeypatch) -> None:
    monkeypatch.setattr(turn_module.log_stream, "log_event", _noop_log)
    live = _live()
    adapter = _FakeAdapter()
    live.adapter = adapter  # type: ignore[assignment]
    live._line_pending = True
    live._line_kind = "user"
    await adapter.events.put(BackendEvent(type="assistant_delta", message="半句"))
    await adapter.events.put(BackendEvent(type="line_complete"))

    loop = asyncio.get_running_loop()
    res = await _handler()._await_line_complete(
        live, loop.time() + 1.0, reason="failed-line"
    )
    assert res == "complete"
    assert live._line_pending is False
    assert live._line_kind is None
    assert live._assistant_buf == ["半句"]


async def test_await_line_complete_eof_and_tearing_down(monkeypatch) -> None:
    monkeypatch.setattr(turn_module.log_stream, "log_event", _noop_log)
    live = _live()
    adapter = _FakeAdapter()
    live.adapter = adapter  # type: ignore[assignment]
    live._line_pending = True
    await adapter.events.put(None)
    loop = asyncio.get_running_loop()
    assert (
        await _handler()._await_line_complete(live, loop.time() + 1.0, reason="eof")
        == "eof"
    )

    live._tearing_down = True
    assert (
        await _handler()._await_line_complete(live, loop.time() + 1.0, reason="td")
        == "tearing_down"
    )


async def test_await_line_complete_timeout(monkeypatch) -> None:
    monkeypatch.setattr(turn_module.log_stream, "log_event", _noop_log)
    live = _live()
    live.adapter = _FakeAdapter()  # type: ignore[assignment]
    live._line_pending = True
    loop = asyncio.get_running_loop()
    res = await _handler()._await_line_complete(
        live, loop.time() + 0.05, reason="timeout"
    )
    assert res == "timeout"


async def test_stale_line_complete_only_counts(monkeypatch) -> None:
    monkeypatch.setattr(turn_module.log_stream, "log_event", _noop_log)
    live = _live()
    adapter = _FakeAdapter()
    live.adapter = adapter  # type: ignore[assignment]
    live._line_pending = False
    await adapter.events.put(BackendEvent(type="line_complete"))

    loop = asyncio.get_running_loop()
    res = await _handler()._await_line_complete(
        live, loop.time() + 1.0, reason="stale"
    )
    assert res == "complete"
    assert live._stale_line_completes == 1
    assert live._line_pending is False


async def test_finalize_turn_is_idempotent(db_session, monkeypatch) -> None:
    monkeypatch.setattr(turn_module.log_stream, "log_event", _noop_log)
    conv = Conversation(
        id=uuid.uuid4(),
        session_type=SessionType.DESIGN_TASTE_FRONTEND,
        status=SessionStatus.LIVE,
        login_name="tester",
    )
    db_session.add(conv)
    await db_session.flush()

    turn = ConversationTurn(
        id=uuid.uuid4(),
        conversation_id=conv.id,
        turn_index=0,
        prompt="继续",
        status=TurnStatus.RUNNING,
    )
    # CAS 版 _finalize_turn 不再负责插入轮次行（生产链路在 stream_turn 开头
    # 已 db.add + commit），测试同样先落库。
    db_session.add(turn)
    await db_session.commit()

    handler = _handler()

    async def _no_artifacts(_live, _turn, _db):
        return False

    async def _no_prune(_live, _db):
        return 0

    handler._register_artifacts = _no_artifacts  # type: ignore[method-assign]
    handler._prune_artifact_turns = _no_prune  # type: ignore[method-assign]

    live = _live()
    live.sid = conv.id
    live._turn_index = 0
    live._current_turn = turn

    first = await handler._finalize_turn(
        live, turn, db_session, TurnStatus.FAILED, "模型异常"
    )
    # 新契约：返回 FinalizeTurnResult，CAS 胜出 rowcount=1。
    assert first.rowcount == 1
    assert first.status is TurnStatus.FAILED
    assert first.has_artifact is False
    assert live._turn_index == 1
    assert live._turn_finalized is True
    assert live._turn_finalizing is False

    second = await handler._finalize_turn(
        live, turn, db_session, TurnStatus.FAILED, "再次收尾"
    )
    # 幂等：CAS 让位，rowcount=0，不再自增、不覆盖 error_message。
    assert second.rowcount == 0
    assert second.status is TurnStatus.FAILED
    assert live._turn_index == 1  # 幂等：不再自增

    row = (
        await db_session.execute(
            select(ConversationTurn).where(ConversationTurn.id == turn.id)
        )
    ).scalar_one()
    assert row.status is TurnStatus.FAILED
    assert row.error_message == "模型异常"


async def test_empty_reply_nudge_consumes_failed_line_before_nudge(
    db_session, monkeypatch
) -> None:
    """P0-A 主链路：失败行的 line_complete 被消费后，催答的产出才归属本轮。"""
    monkeypatch.setattr(turn_module.log_stream, "log_event", _noop_log)

    conv = Conversation(
        id=uuid.uuid4(),
        session_type=SessionType.DESIGN_TASTE_FRONTEND,
        status=SessionStatus.LIVE,
        login_name="tester",
    )
    db_session.add(conv)
    await db_session.commit()

    live = _live()
    live.sid = conv.id
    live.state = SessionState.HOT
    live.ready = True
    live.permission_policy = "full_auto"
    live.container_permission_mode = "full_auto"
    live._turn_index = 0

    # 失败行：error + 它自己的 line_complete；催答行：delta + 它自己的 line_complete。
    adapter = _ScriptedAdapter(
        {
            "继续": [
                BackendEvent(type="error", message=_OH_EMPTY_RAW),
                BackendEvent(type="line_complete"),
            ],
            turn_module.EMPTY_REPLY_NUDGE: [
                BackendEvent(type="assistant_delta", message="好的"),
                BackendEvent(type="line_complete"),
            ],
        }
    )
    live.adapter = adapter  # type: ignore[assignment]

    sup = SessionSupervisor()
    sup._sessions[conv.id] = live

    async def _no_artifacts(_live, _turn, _db):
        return False

    async def _no_prune(_live, _db):
        return 0

    sup._register_artifacts = _no_artifacts  # type: ignore[method-assign]
    sup._prune_artifact_turns = _no_prune  # type: ignore[method-assign]

    frames = []
    async for frame in sup.stream_turn(conv.id, "继续", db=db_session):
        frames.append(frame)

    kinds = [f.get("type") for f in frames]
    assert "turn_retrying" in kinds
    assert kinds[-1] == "turn_complete"
    assert adapter.submitted == ["继续", turn_module.EMPTY_REPLY_NUDGE]
    assert live._line_pending is False
    assert live._line_seq == 2  # 用户行 + 催答行
    assert live._turn_index == 1
    assert live._turn_finalized is True

    row = (
        await db_session.execute(
            select(ConversationTurn).where(
                ConversationTurn.conversation_id == conv.id
            )
        )
    ).scalar_one()
    assert row.status is TurnStatus.COMPLETED
    assert row.assistant_text == "好的"


async def test_recovery_context_is_merged_into_user_line(db_session, monkeypatch) -> None:
    """恢复上下文不再单独 submit：它与用户文本合并成一条 oh 行，只有一个
    line_complete，避免恢复行的哨兵晚到污染用户轮次。"""
    monkeypatch.setattr(turn_module.log_stream, "log_event", _noop_log)

    conv = Conversation(
        id=uuid.uuid4(),
        session_type=SessionType.DESIGN_TASTE_FRONTEND,
        status=SessionStatus.LIVE,
        login_name="tester",
        turn_count=1,
    )
    db_session.add(conv)
    await db_session.flush()
    db_session.add(
        ConversationTurn(
            id=uuid.uuid4(),
            conversation_id=conv.id,
            turn_index=0,
            prompt="上一轮被中断",
            status=TurnStatus.INTERRUPTED,
            tool_events=(
                '[{"role":"tool","kind":"call","tool":"write_file",'
                '"input":{"path":"a.html"}}]'
            ),
        )
    )
    await db_session.commit()

    live = _live()
    live.sid = conv.id
    live.state = SessionState.HOT
    live.ready = True
    live.permission_policy = "full_auto"
    live.container_permission_mode = "full_auto"
    live._turn_index = 1
    live._recovery_consumed_turn = -1
    adapter = _AutoReplyAdapter()
    live.adapter = adapter  # type: ignore[assignment]

    sup = SessionSupervisor()
    sup._sessions[conv.id] = live

    async def _no_artifacts(_live, _turn, _db):
        return False

    async def _no_prune(_live, _db):
        return 0

    sup._register_artifacts = _no_artifacts  # type: ignore[method-assign]
    sup._prune_artifact_turns = _no_prune  # type: ignore[method-assign]

    frames = []
    async for frame in sup.stream_turn(conv.id, "继续", db=db_session):
        frames.append(frame)

    assert any(f.get("type") == "context_recovered" for f in frames)
    assert len(adapter.submitted) == 1  # 只提交一条合并行
    assert adapter.submitted[0].endswith("继续")
    assert "用户诉求" in adapter.submitted[0] or "上一轮" in adapter.submitted[0]
    assert live._line_seq == 1
    assert live._turn_index == 2

    row = (
        await db_session.execute(
            select(ConversationTurn).where(
                ConversationTurn.conversation_id == conv.id,
                ConversationTurn.turn_index == 1,
            )
        )
    ).scalar_one()
    assert row.status is TurnStatus.COMPLETED
