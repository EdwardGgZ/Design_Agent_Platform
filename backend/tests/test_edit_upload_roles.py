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
