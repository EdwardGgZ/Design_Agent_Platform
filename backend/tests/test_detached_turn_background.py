"""关页后台继续（detached turn）生命周期单测。

覆盖 `SessionSupervisor._idle_evict` 的后台分支、后台上限 watchdog 与
`attach_ws` 的回连清理。用 fake `LiveSession` + monkeypatch 掉
`interrupt` / `_evict`，不触碰真实容器、DB 与 MQ。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path

import pytest

from app.config import settings
from app.session import logs as log_stream
from app.session.lifecycle import SessionState
from app.session.live_session import LiveSession
from app.session.supervisor import SessionSupervisor


def make_live(
    *,
    busy: bool = False,
    state: SessionState = SessionState.WARM,
    ready: bool = True,
) -> LiveSession:
    live = LiveSession(
        sid=uuid.uuid4(),
        login_name="tester",
        cwd=Path("/tmp"),
        session_id="sid",
        session_type="design-taste-frontend",
        permission_policy="full_auto",
        extra_args=[],
        epoch=1,
    )
    live.state = state
    live.ready = ready
    live._busy = busy
    return live


@pytest.fixture
def sup_and_calls(monkeypatch):
    supervisor = SessionSupervisor()
    calls: list[str] = []

    async def fake_interrupt(sid):
        calls.append("interrupt")

    async def fake_evict(live):
        calls.append("evict")
        return True

    async def fake_log_event(*args, **kwargs):
        return None

    monkeypatch.setattr(supervisor, "interrupt", fake_interrupt)
    monkeypatch.setattr(supervisor, "_evict", fake_evict)
    monkeypatch.setattr(log_stream, "log_event", fake_log_event)
    monkeypatch.setattr(settings, "idle_grace_seconds", 0)
    monkeypatch.setattr(settings, "detached_turn_keep_running", True)
    monkeypatch.setattr(settings, "detached_turn_max_seconds", 0)

    yield supervisor, calls

    for live in list(supervisor._sessions.values()):
        supervisor._cancel_idle_timer(live)
        supervisor._cancel_detached_watch(live)
        supervisor._cancel_no_activity_timer(live)


async def test_detached_busy_turn_keeps_running(sup_and_calls) -> None:
    supervisor, calls = sup_and_calls
    live = make_live(busy=True)

    await supervisor._idle_evict(live)

    assert calls == []
    assert live.detached_since is not None


async def test_idle_evict_skips_when_another_tab_connected(
    sup_and_calls,
) -> None:
    """同会话还有其它 WS 连接：不算后台，不启动后台判定。"""
    supervisor, calls = sup_and_calls
    live = make_live(busy=True)
    live.ws_connections.add(object())

    await supervisor._idle_evict(live)

    assert calls == []
    assert live.detached_since is None


async def test_kill_switch_restores_interrupt_and_evict(
    sup_and_calls, monkeypatch
) -> None:
    supervisor, calls = sup_and_calls
    monkeypatch.setattr(settings, "detached_turn_keep_running", False)
    live = make_live(busy=True)

    await supervisor._idle_evict(live)

    assert calls == ["interrupt", "evict"]
    assert live.detached_since is None


async def test_idle_session_still_evicted(sup_and_calls) -> None:
    supervisor, calls = sup_and_calls
    live = make_live(busy=False)

    await supervisor._idle_evict(live)

    assert calls == ["evict"]


async def test_done_turn_task_does_not_block_eviction(sup_and_calls) -> None:
    """turn_complete 后 task 已 done 但引用未清空：不能误判为仍在生成。"""
    supervisor, calls = sup_and_calls
    live = make_live(busy=False)

    async def _noop() -> None:
        return None

    task = asyncio.create_task(_noop())
    await task
    assert task.done()
    live._turn_task = task

    await supervisor._idle_evict(live)

    assert calls == ["evict"]


async def test_deactivate_keeps_interrupt_for_done_turn_task(sup_and_calls) -> None:
    """显式切走必须保持保守语义：task 已 done 也先 interrupt，再驱逐。"""
    supervisor, calls = sup_and_calls
    live = make_live(busy=False)
    supervisor._sessions[live.sid] = live

    async def _noop() -> None:
        return None

    task = asyncio.create_task(_noop())
    await task
    live._turn_task = task

    await supervisor.deactivate(live.sid)

    assert calls == ["interrupt", "evict"]


async def test_detach_ws_starts_idle_timer_from_warm(
    sup_and_calls, monkeypatch
) -> None:
    """冷启动后状态停在 WARM 时关页也要启动计时，不能漏驱逐。"""
    supervisor, _ = sup_and_calls
    live = make_live(busy=False, state=SessionState.WARM)
    supervisor._sessions[live.sid] = live
    ws = object()
    live.ws_connections.add(ws)
    started: list[uuid.UUID] = []
    monkeypatch.setattr(
        supervisor, "_start_idle_timer", lambda target: started.append(target.sid)
    )

    supervisor.detach_ws(live.sid, ws)

    assert started == [live.sid]
    assert live.state == SessionState.WARM


async def test_attach_ws_clears_background_window(
    sup_and_calls, monkeypatch
) -> None:
    supervisor, _ = sup_and_calls
    monkeypatch.setattr(settings, "detached_turn_max_seconds", 60)
    live = make_live(busy=True)
    supervisor._sessions[live.sid] = live
    live.detached_since = time.monotonic()
    supervisor._start_detached_watch(live)
    watch_task = live._detached_task
    assert watch_task is not None

    supervisor.attach_ws(live.sid, object())

    assert live.detached_since is None
    # watchdog 不取消（它可能正处在 interrupt/evict 中途），醒来后自行 no-op。
    assert live._detached_task is watch_task


async def test_detached_watch_interrupts_after_max(sup_and_calls, monkeypatch) -> None:
    supervisor, calls = sup_and_calls
    monkeypatch.setattr(settings, "detached_turn_max_seconds", 0)
    live = make_live(busy=True)
    live.detached_since = time.monotonic()

    await supervisor._detached_watch(live)

    assert calls == ["interrupt", "evict"]


async def test_detached_watch_skips_after_reconnect(
    sup_and_calls, monkeypatch
) -> None:
    supervisor, calls = sup_and_calls
    monkeypatch.setattr(settings, "detached_turn_max_seconds", 0)
    live = make_live(busy=True)
    live.detached_since = time.monotonic()
    live.ws_connections.add(object())

    await supervisor._detached_watch(live)

    assert calls == []


async def test_detached_watch_skips_finished_turn(
    sup_and_calls, monkeypatch
) -> None:
    supervisor, calls = sup_and_calls
    monkeypatch.setattr(settings, "detached_turn_max_seconds", 0)
    live = make_live(busy=False)
    live.detached_since = time.monotonic()

    await supervisor._detached_watch(live)

    assert calls == []


async def test_not_ready_rearms_idle_timer(sup_and_calls, monkeypatch) -> None:
    supervisor, calls = sup_and_calls
    live = make_live(busy=True, ready=False)
    rearmed: list[uuid.UUID] = []

    monkeypatch.setattr(
        supervisor, "_start_idle_timer", lambda target: rearmed.append(target.sid)
    )

    await supervisor._idle_evict(live)

    assert rearmed == [live.sid]
    assert calls == []


async def test_start_detached_watch_disabled_when_zero(sup_and_calls) -> None:
    supervisor, _ = sup_and_calls
    live = make_live(busy=True)

    supervisor._start_detached_watch(live)

    assert live._detached_task is None


async def test_cancel_helpers_never_cancels_current_task(sup_and_calls) -> None:
    """watchdog 自己触发 evict 时，_cancel_helpers 不能 cancel/await 自身。"""
    supervisor, _ = sup_and_calls
    live = make_live(busy=True)
    current = asyncio.current_task()
    assert current is not None
    live._detached_task = current

    await supervisor._cancel_helpers(live)

    assert live._detached_task is None
    assert not current.cancelled()
