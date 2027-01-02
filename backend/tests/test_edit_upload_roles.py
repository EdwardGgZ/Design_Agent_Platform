"""编辑专区的上传角色：页面与需求文档可以混传，但至少要有一个页面。

覆盖三个易漂移点：
  1. 编辑会话允许只传需求文档（pdf/docx/md），上传阶段不拦；
  2. 提交轮次时校验「目录里至少一个 source」，生成会话不受影响；
  3. 附件淘汰先淘汰需求文档、后淘汰源文件（页面是改造基线，不能被后补的
     说明材料按 mtime 挤掉）。
"""

from __future__ import annotations

import os
from pathlib import Path

from app.core.document_parser import (
    ROLE_REQUIREMENT,
    ROLE_SOURCE,
    edit_source_error,
    is_edit_session,
    write_uploaded_manifest,
)
from app.db.models import SessionType
from app.routers.sessions import MAX_REQ_DOCS, _evict_oldest_docs

EDIT = SessionType.DESIGN_TASTE_FRONTEND_EDIT
GEN = SessionType.DESIGN_TASTE_FRONTEND


def _mk(req_dir: Path, name: str, mtime: float) -> Path:
    """写一个附件文件并设定 mtime（清单另由 _manifest 写，角色只记 source）。"""
    req_dir.mkdir(parents=True, exist_ok=True)
    p = req_dir / name
    p.write_text("x", encoding="utf-8")
    os.utime(p, (mtime, mtime))
    return p


def _manifest(req_dir: Path, files: list[tuple[str, str]]) -> None:
    write_uploaded_manifest(
        req_dir,
        {name for name, _ in files},
        {name: role for name, role in files if role == ROLE_SOURCE},
    )


def test_is_edit_session_accepts_enum_and_string():
    assert is_edit_session(EDIT)
    assert is_edit_session("design-taste-frontend-edit")
    assert not is_edit_session(GEN)
    assert not is_edit_session(None)


def test_edit_session_with_only_docs_is_rejected(tmp_path):
    """只传改造需求说明、没传页面：提交时报错（上传阶段本身是放行的）。"""
    req_dir = tmp_path / "requirement-docs" / "sid"
    _mk(req_dir, "改造说明.docx", 1000)
    _manifest(req_dir, [("改造说明.docx", ROLE_REQUIREMENT)])

    err = edit_source_error(req_dir, EDIT)
    assert err is not None
    assert "待编辑的页面" in err


def test_edit_session_with_page_passes(tmp_path):
    """页面 + 改造说明混传：通过。"""
    req_dir = tmp_path / "requirement-docs" / "sid"
    _mk(req_dir, "订单列表.html", 900)
    _mk(req_dir, "改造说明.docx", 1000)
    _manifest(
        req_dir,
        [("订单列表.html", ROLE_SOURCE), ("改造说明.docx", ROLE_REQUIREMENT)],
    )

    assert edit_source_error(req_dir, EDIT) is None


def test_generation_session_needs_no_source(tmp_path):
    """生成专区只传需求文档是正常路径，不能被这条校验拦住。"""
    req_dir = tmp_path / "requirement-docs" / "sid"
    _mk(req_dir, "需求说明.docx", 1000)
    _manifest(req_dir, [("需求说明.docx", ROLE_REQUIREMENT)])

    assert edit_source_error(req_dir, GEN) is None
    # 目录不存在也返回 None：生成会话不上传任何附件同样合法
    assert edit_source_error(tmp_path / "nope", GEN) is None


def test_evict_keeps_source_before_docs(tmp_path):
    """超限淘汰时页面最旧也保留：先淘汰需求文档。"""
    # 1 个页面（mtime 最小）+ MAX_REQ_DOCS 个文档 → 超限 1 个
    req_dir = tmp_path / "requirement-docs" / "sid"
    _mk(req_dir, "订单列表.html", 100)
    docs = [f"说明{i}.docx" for i in range(MAX_REQ_DOCS)]
    for i, name in enumerate(docs):
        _mk(req_dir, name, 200 + i)
    _manifest(
        req_dir,
        [("订单列表.html", ROLE_SOURCE)] + [(n, ROLE_REQUIREMENT) for n in docs],
    )

    total, evicted = _evict_oldest_docs(req_dir)

    assert total == MAX_REQ_DOCS
    assert evicted == [docs[0]]
    assert (req_dir / "订单列表.html").is_file()
    assert not (req_dir / docs[0]).exists()


def test_evict_still_converges_with_only_sources(tmp_path):
    """全是页面/截图时按 mtime 旧→新淘汰，上限照样收敛。"""
    req_dir = tmp_path / "requirement-docs" / "sid"
    names = [f"截图{i}.png" for i in range(MAX_REQ_DOCS + 2)]
    for i, name in enumerate(names):
        _mk(req_dir, name, 100 + i)
    _manifest(req_dir, [(n, ROLE_SOURCE) for n in names])

    total, evicted = _evict_oldest_docs(req_dir)

    assert total == MAX_REQ_DOCS
    assert evicted == names[:2]
    assert not (req_dir / names[0]).exists()
    assert (req_dir / names[-1]).is_file()


def test_save_requirement_docs_does_not_double_hash_or_move_source(tmp_path):
    """停用存档时 sid 已是 derive id：不得二次哈希把原目录文件搬走导致重进丢失关联。"""
    from unittest.mock import MagicMock

    from app.core.document_parser import REQ_DIR_NAME
    from app.runtime.factory import derive_session_id
    from app.store.session import SessionStore, _module_for

    module = _module_for(EDIT.value)
    cwd = tmp_path / module / "11111111-2222-3333-4444-555555555555"
    cwd.mkdir(parents=True)
    derived_sid = derive_session_id(cwd)

    req_dir = tmp_path / module / REQ_DIR_NAME / derived_sid
    _mk(req_dir, "订单列表.html", 1000)
    _manifest(req_dir, [("订单列表.html", ROLE_SOURCE)])

    store = object.__new__(SessionStore)
    store._bucket = "sessions"
    store._prefix = ""
    store._workspace_root = tmp_path
    store._client = MagicMock()

    store._save_requirement_docs(
        login_name="alice",
        sid=derived_sid,
        session_type=EDIT.value,
        prefix=f"alice/{module}/{derived_sid}",
    )

    # 1) 归档已上传 MinIO
    store._client.put_object.assert_called_once()
    args, _ = store._client.put_object.call_args
    assert args[1] == f"alice/{module}/{derived_sid}/requirement-docs.tar.gz"

    # 2) 原目录完好无损，没有出现二次哈希目录
    req_root = tmp_path / module / REQ_DIR_NAME
    assert [p.name for p in req_root.iterdir()] == [derived_sid]
    assert (req_dir / "订单列表.html").is_file()
    assert (req_dir / "_uploaded.json").is_file()
    assert edit_source_error(req_dir, EDIT) is None


def test_restore_requirement_docs_with_derived_workspace_dir(tmp_path):
    """恢复存档时 workspace_dir 缺省为 {module}/{sid}：不得二次哈希写错落点。"""
    from unittest.mock import MagicMock

    from app.core.document_parser import REQ_DIR_NAME, collect_all_tar
    from app.runtime.factory import derive_session_id
    from app.store.session import SessionStore, _module_for

    module = _module_for(EDIT.value)
    cwd = tmp_path / "src" / module / "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    cwd.mkdir(parents=True)
    derived_sid = derive_session_id(cwd)

    src_req = tmp_path / "src" / module / REQ_DIR_NAME / derived_sid
    _mk(src_req, "页面.html", 1000)
    _manifest(src_req, [("页面.html", ROLE_SOURCE)])
    tar_bytes = collect_all_tar(src_req)

    dest_root = tmp_path / "dest"
    resp = MagicMock()
    resp.read.return_value = tar_bytes

    store = object.__new__(SessionStore)
    store._bucket = "sessions"
    store._prefix = ""
    store._workspace_root = dest_root
    store._client = MagicMock()
    store._client.get_object.return_value = resp

    ok = store._restore_requirement_docs(
        login_name="alice",
        sid=derived_sid,
        module=module,
        workspace_dir=dest_root / module / derived_sid,
    )

    assert ok is True
    req_root = dest_root / module / REQ_DIR_NAME
    assert [p.name for p in req_root.iterdir()] == [derived_sid]
    restored_dir = req_root / derived_sid
    assert edit_source_error(restored_dir, EDIT) is None


def test_resolve_req_dir_with_heal_recovers_missing_source(tmp_path, monkeypatch):
    """backend 本地目录为空时，提交校验前自动从 MinIO 自愈拉回页面与清单。"""
    import asyncio
    from types import SimpleNamespace

    from app.pool import requirement_docs as req_mod

    cwd = tmp_path / "frontend-edit" / "99999999-8888-7777-6666-555555555555"
    cwd.mkdir(parents=True)
    derived_sid = "99999999-8888-7777-6666-555555555555-abcdef123456"
    live = SimpleNamespace(
        cwd=str(cwd),
        session_id=derived_sid,
        session_type=EDIT,
        login_name="alice",
    )

    called = {"count": 0}

    async def _fake_heal(live_obj, module: str, req_dir: Path) -> bool:
        called["count"] += 1
        _mk(req_dir, "主页.html", 1000)
        _manifest(req_dir, [("主页.html", ROLE_SOURCE)])
        return True

    monkeypatch.setattr(req_mod, "_self_heal_from_minio", _fake_heal)

    req_dir = asyncio.run(req_mod.resolve_req_dir_with_heal(live))
    assert called["count"] == 1
    assert edit_source_error(req_dir, EDIT) is None

    # 目录已有文件后再次调用不再触发 MinIO 自愈
    req_dir_again = asyncio.run(req_mod.resolve_req_dir_with_heal(live))
    assert req_dir_again == req_dir
    assert called["count"] == 1
