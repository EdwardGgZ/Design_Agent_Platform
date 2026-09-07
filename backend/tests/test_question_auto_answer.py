"""全自动模式下「智能体提问」超时自动作答的测试用例。

覆盖点（question_auto_answer）：
- `full_auto` + `kind=question`：等待 `question_auto_answer_seconds` 后以
  `question_auto_answer_text` 代替用户作答，轮次继续 —— 不下发
  `approval_timeout`（否则前端把轮次误标失败）；
- `default` + `kind=question`：维持原语义 —— 空答案 + `approval_timeout`；
- `kind=permission`：不受本次改动影响 —— 拒绝 + `approval_timeout`；
- 合成事件 `question_auto_answered` 映射为同名 WS 帧（带 request_id / answer）。

oh 的 ask_user_question 入参只有纯文本 question（无结构化 options），
故「默认选项」只能以「按你推荐的来」的授权文本形式代答。
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

from app.config import settings
from app.core.protocol import BackendEvent
from app.session.live_session import LiveSession
from app.session.turn import TurnHandler


class _FakeAdapter:
    """最小 ProtocolAdapter 替身：记录回写内容 + 注入的合成事件。"""

    def __init__(self) -> None:
        self.events: asyncio.Queue[BackendEvent] = asyncio.Queue()
        self.questions: list[tuple[str, str]] = []
        self.permissions: list[tuple[str, bool, Any]] = []

    async def respond_question(self, request_id: str, answer: str) -> None:
        self.questions.append((request_id, answer))

    async def respond_permission(self, request_id: str, allowed: bool, reply=None) -> None:
        self.permissions.append((request_id, allowed, reply))


def _live(policy: str) -> LiveSession:
    live = LiveSession(
        sid=uuid.uuid4(),
        login_name="tester",
        cwd=Path("/tmp"),
        session_id="sess-1",
        session_type="design-workspace",
        permission_policy=policy,
        extra_args=[],
        epoch=1,
    )
    live.adapter = _FakeAdapter()  # type: ignore[assignment]
    return live


def _event(kind: str, rid: str = "req-1") -> BackendEvent:
    return BackendEvent(
        type="modal_request",
        modal={"kind": kind, "request_id": rid, "question": "选哪个方案？"},
    )


def _drain(live: LiveSession) -> list[BackendEvent]:
    adapter: _FakeAdapter = live.adapter  # type: ignore[assignment]
    drained: list[BackendEvent] = []
    while not adapter.events.empty():
        drained.append(adapter.events.get_nowait())
    return drained


async def test_full_auto_question_timeout_auto_answers(monkeypatch) -> None:
    """full_auto：超时以推荐授权文本代答，且不判失败。"""
    monkeypatch.setattr(settings, "question_auto_answer_seconds", 0.05)
    live = _live("full_auto")

    await TurnHandler()._await_approval(live, _event("question"))
    await asyncio.sleep(0.2)

    adapter: _FakeAdapter = live.adapter  # type: ignore[assignment]
    assert adapter.questions == [("req-1", settings.question_auto_answer_text)]
    assert adapter.questions[0][1] != ""
    assert not adapter.permissions
    events = _drain(live)
    assert [e.type for e in events] == ["question_auto_answered"]
    assert events[0].item == {
        "request_id": "req-1",
        "answer": settings.question_auto_answer_text,
    }
    assert live._pending_approvals == {}


async def test_default_question_timeout_still_rejects(monkeypatch) -> None:
    """default：提问超时维持原「空答案 + 拒绝」语义。"""
    monkeypatch.setattr(settings, "approval_timeout_seconds", 0.05)
    live = _live("default")

    await TurnHandler()._await_approval(live, _event("question"))
    await asyncio.sleep(0.2)

    adapter: _FakeAdapter = live.adapter  # type: ignore[assignment]
    assert adapter.questions == [("req-1", "")]
    events = _drain(live)
    assert [e.type for e in events] == ["approval_timeout"]


async def test_permission_timeout_unaffected(monkeypatch) -> None:
    """权限类审批不受影响：仍为拒绝 + approval_timeout。"""
    monkeypatch.setattr(settings, "approval_timeout_seconds", 0.05)
    live = _live("full_auto")

    await TurnHandler()._await_approval(live, _event("permission"))
    await asyncio.sleep(0.2)

    adapter: _FakeAdapter = live.adapter  # type: ignore[assignment]
    assert adapter.permissions == [("req-1", False, "reject")]
    assert not adapter.questions
    assert [e.type for e in _drain(live)] == ["approval_timeout"]


async def test_default_question_ignores_auto_answer_timeout(monkeypatch) -> None:
    """非 full_auto 不使用短超时：短时限到期后仍挂起等待用户。"""
    monkeypatch.setattr(settings, "question_auto_answer_seconds", 0.05)
    monkeypatch.setattr(settings, "approval_timeout_seconds", 300)
    live = _live("default")

    await TurnHandler()._await_approval(live, _event("question"))
    await asyncio.sleep(0.2)

    adapter: _FakeAdapter = live.adapter  # type: ignore[assignment]
    assert adapter.questions == []
    assert _drain(live) == []
    assert "req-1" in live._pending_approvals
    # 收尾：取消挂起的超时任务，避免测试结束时遗留 pending task
    task = live._approval_timeout_tasks.pop("req-1", None)
    if task is not None:
        task.cancel()


def test_map_event_question_auto_answered_frame() -> None:
    """合成事件映射为同名 WS 帧（非 turn_error）。"""
    live = _live("full_auto")
    event = BackendEvent(
        type="question_auto_answered",
        item={"request_id": "req-1", "answer": "自动作答"},
        message="auto",
    )
    frame = TurnHandler()._map_event(live, event, 3)
    assert frame == {
        "type": "question_auto_answered",
        "request_id": "req-1",
        "answer": "自动作答",
        "turn_index": 3,
    }
