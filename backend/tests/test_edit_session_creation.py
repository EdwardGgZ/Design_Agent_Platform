"""存量页面编辑会话：类型同源性 + 提示词互斥。

覆盖三个易漂移点：
  1. 容器 /activate 收到的 session_type 必须与 DB / LiveSession 同源
     （未显式传类型时不能再退化成 "unknown"）；
  2. 编辑会话只注入 edit.md，不叠加 generation-mode 段；
  3. --append-system-prompt 始终只有一个参数对（多段靠 marker 合并）。
"""

from __future__ import annotations

import json
from pathlib import Path

from app.config import settings
from app.db.models import SessionType
from app.session.supervisor import SessionSupervisor

EDIT_MARKER = "prototype-edit:v1"


def _write_skill_templates(root: Path) -> None:
    """最小技能目录：编辑规范 + 生成模式模板。"""
    references = root / "design-taste-frontend/references"
    references.mkdir(parents=True)
    (references / "edit.md").write_text(
        f"# 存量页面编辑规范（{EDIT_MARKER}）\n只改用户要求的部分。",
        encoding="utf-8",
    )
    modes = references / "generation-modes"
    modes.mkdir()
    (modes / "pc.md").write_text("# PC 规范\n桌面布局", encoding="utf-8")


class _RecordingPool:
    """记录 acquire 实参，便于断言容器侧拿到的类型。"""

    def __init__(self) -> None:
        self.kwargs: dict | None = None

    async def acquire(self, *args, **kwargs):
        self.kwargs = kwargs
        return object()

    async def release(self, sid):
        return None


def _build_supervisor(pool: _RecordingPool) -> SessionSupervisor:
    supervisor = object.__new__(SessionSupervisor)
    supervisor.pool = pool
    supervisor._sessions = {}

    async def fake_spawn(live, *, resume, backend):
        return None

    supervisor._spawn = fake_spawn
    supervisor._backend_env = lambda login_name, session_id=None: {}
    return supervisor


def _prompt_of(conversation) -> str:
    args = json.loads(conversation.extra_args or "[]")
    assert args.count("--append-system-prompt") == 1
    return args[args.index("--append-system-prompt") + 1]


async def test_edit_session_injects_edit_prompt_only(
    db_session, tmp_path, monkeypatch
):
    _write_skill_templates(tmp_path)
    monkeypatch.setattr(settings, "skills_root", str(tmp_path))
    monkeypatch.setattr(settings, "workspace_root", str(tmp_path / "workspaces"))

    pool = _RecordingPool()
    supervisor = _build_supervisor(pool)

    conversation = await supervisor.create_session(
        db=db_session,
        login_name="test-user",
        session_type=SessionType.DESIGN_TASTE_FRONTEND_EDIT,
    )

    assert conversation.session_type is SessionType.DESIGN_TASTE_FRONTEND_EDIT
    assert pool.kwargs is not None
    assert pool.kwargs["session_type"] == "design-taste-frontend-edit"

    prompt = _prompt_of(conversation)
    assert EDIT_MARKER in prompt
    # 编辑与生成模式互斥：编辑会话恒 default，不出现 generation-mode 标记
    assert "generation-mode:" not in prompt


async def test_default_type_keeps_container_type_in_sync(
    db_session, tmp_path, monkeypatch
):
    """省略 session_type 时容器侧也必须是生成专区，而非 "unknown"。"""
    _write_skill_templates(tmp_path)
    monkeypatch.setattr(settings, "skills_root", str(tmp_path))
    monkeypatch.setattr(settings, "workspace_root", str(tmp_path / "workspaces"))

    pool = _RecordingPool()
    supervisor = _build_supervisor(pool)

    conversation = await supervisor.create_session(
        db=db_session, login_name="test-user"
    )

    assert conversation.session_type is SessionType.DESIGN_TASTE_FRONTEND
    assert pool.kwargs is not None
    assert pool.kwargs["session_type"] == "design-taste-frontend"
    assert EDIT_MARKER not in _prompt_of(conversation)
