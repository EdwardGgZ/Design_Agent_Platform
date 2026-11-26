from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import settings
from app.db.models import Conversation, SessionStatus, SessionType
from app.plugins.frontend.generation_modes import build_generation_mode_prompt
from app.schemas import SessionCreateRequest
from app.session.supervisor import SessionSupervisor

HEADERS = {"X-User-Login-Name": "test-user"}


def _write_templates(root: Path) -> None:
    directory = root / "design-taste-frontend/references/generation-modes"
    directory.mkdir(parents=True)
    (directory / "pc.md").write_text("# PC 规范\n桌面布局", encoding="utf-8")
    (directory / "mobile.md").write_text("# 移动规范\n单列布局", encoding="utf-8")


def test_create_request_defaults_and_validates_generation_mode():
    request = SessionCreateRequest(session_type=SessionType.DESIGN_TASTE_FRONTEND)
    assert request.generation_mode == "default"

    with pytest.raises(ValidationError):
        SessionCreateRequest(
            session_type=SessionType.DESIGN_TASTE_FRONTEND,
            generation_mode="tablet",
        )

    with pytest.raises(ValidationError):
        SessionCreateRequest(
            session_type=SessionType.DRAWIO_SKILL,
            generation_mode="pc",
        )


def test_generation_prompt_reads_whitelisted_templates(tmp_path, monkeypatch):
    _write_templates(tmp_path)
    monkeypatch.setattr(settings, "skills_root", str(tmp_path))

    assert build_generation_mode_prompt("default") is None
    pc = build_generation_mode_prompt("pc")
    mobile = build_generation_mode_prompt("mobile")
    assert pc is not None and "PC 规范" in pc and "优先于通用桌面布局偏好" in pc
    assert mobile is not None and "移动规范" in mobile

    with pytest.raises(ValueError):
        build_generation_mode_prompt("tablet")


async def test_create_session_snapshots_generation_prompt(
    db_session, tmp_path, monkeypatch
):
    _write_templates(tmp_path)
    monkeypatch.setattr(settings, "skills_root", str(tmp_path))
    monkeypatch.setattr(settings, "workspace_root", tmp_path / "workspaces")

    class FakePool:
        async def acquire(self, *args, **kwargs):
            return object()

        async def release(self, sid):
            return None

    supervisor = object.__new__(SessionSupervisor)
    supervisor.pool = FakePool()
    supervisor._sessions = {}

    async def fake_spawn(live, *, resume, backend):
        return None

    supervisor._spawn = fake_spawn
    supervisor._backend_env = lambda login_name, session_id=None: {}

    conversation = await supervisor.create_session(
        db=db_session,
        login_name="test-user",
        session_type=SessionType.DESIGN_TASTE_FRONTEND,
        generation_mode="pc",
    )

    assert conversation.generation_mode == "pc"
    args = json.loads(conversation.extra_args or "[]")
    prompt = args[args.index("--append-system-prompt") + 1]
    assert "generation-mode:pc" in prompt
    assert "PC 规范" in prompt
    assert "工具调用规范" in prompt


async def test_legacy_conversation_defaults_to_default(db_session):
    conversation = Conversation(
        id=uuid.uuid4(),
        session_type=SessionType.DESIGN_TASTE_FRONTEND,
        status=SessionStatus.LIVE,
        login_name="test-user",
    )
    db_session.add(conversation)
    await db_session.commit()
    await db_session.refresh(conversation)
    assert conversation.generation_mode == "default"


async def test_detail_and_list_return_generation_mode(client, db_session):
    conversation = Conversation(
        id=uuid.uuid4(),
        session_type=SessionType.DESIGN_TASTE_FRONTEND,
        status=SessionStatus.LIVE,
        login_name="test-user",
        generation_mode="mobile",
    )
    db_session.add(conversation)
    await db_session.commit()

    detail = await client.get(f"/v1/sessions/{conversation.id}", headers=HEADERS)
    assert detail.status_code == 200
    assert detail.json()["generation_mode"] == "mobile"

    listing = await client.get("/v1/sessions", headers=HEADERS)
    assert listing.status_code == 200
    item = next(
        item
        for item in listing.json()["items"]
        if item["session_id"] == str(conversation.id)
    )
    assert item["generation_mode"] == "mobile"
