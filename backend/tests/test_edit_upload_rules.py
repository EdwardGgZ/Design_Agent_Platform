"""编辑专区的两条上传准入规则 + 交付口径分流。

覆盖：
  1. ``source`` 角色只能用在编辑会话（生成会话收到它会把「改副本」的指令
     注入给从零生成的模型）；
  2. 一个编辑会话只允许一个待改页面源码（一轮只登记一个产物），
     截图不算页面、同名覆盖不算冲突；
  3. HTML 与 Vue 的交付口径分开：Vue 不能同时被要求「完整单文件」和
     「保留 import」。
"""

from __future__ import annotations

from pathlib import Path

from app.core.document_parser import (
    ROLE_REQUIREMENT,
    ROLE_SOURCE,
    adopt_legacy_req_dir,
    build_attachment_context,
    page_source_conflict,
    read_upload_roles,
    requirement_dir,
    source_role_error,
    write_uploaded_manifest,
)
from app.db.models import SessionType

EDIT = SessionType.DESIGN_TASTE_FRONTEND_EDIT
GEN = SessionType.DESIGN_TASTE_FRONTEND


def _mk(req_dir: Path, name: str) -> Path:
    req_dir.mkdir(parents=True, exist_ok=True)
    p = req_dir / name
    p.write_text("<html></html>", encoding="utf-8")
    return p


def _manifest(req_dir: Path, files: list[tuple[str, str]]) -> None:
    write_uploaded_manifest(
        req_dir,
        {name for name, _ in files},
        {name: role for name, role in files if role == ROLE_SOURCE},
    )


# ── 1. source 角色只在编辑会话成立 ──────────────────────────────────────────


def test_source_role_rejected_outside_edit_session():
    assert source_role_error(EDIT) is None
    assert source_role_error("design-taste-frontend-edit") is None
    assert source_role_error(GEN) is not None
    assert "存量页面编辑" in source_role_error(GEN)


# ── 2. 一个会话只能改一个页面 ──────────────────────────────────────────────


def test_second_page_source_is_rejected(tmp_path):
    req_dir = tmp_path / "requirement-docs" / "sid"
    _mk(req_dir, "订单列表.html")
    _manifest(req_dir, [("订单列表.html", ROLE_SOURCE)])

    err = page_source_conflict(req_dir, "用户详情.vue")
    assert err is not None
    assert "订单列表.html" in err
    # 提示要给出两条可执行的出路，而不是只说「不允许」
    assert "删掉" in err and "新开" in err


def test_same_name_overwrite_is_not_a_conflict(tmp_path):
    req_dir = tmp_path / "requirement-docs" / "sid"
    _mk(req_dir, "订单列表.html")
    _manifest(req_dir, [("订单列表.html", ROLE_SOURCE)])

    assert page_source_conflict(req_dir, "订单列表.html") is None


def test_screenshots_do_not_count_as_pages(tmp_path):
    """多张现状截图是同一页面的基线，不能把后来的页面判成第二个源码。"""
    req_dir = tmp_path / "requirement-docs" / "sid"
    for name in ("现状1.png", "现状2.jpg"):
        _mk(req_dir, name)
    _manifest(req_dir, [("现状1.png", ROLE_SOURCE), ("现状2.jpg", ROLE_SOURCE)])

    assert page_source_conflict(req_dir, "订单列表.html") is None


def test_requirement_doc_does_not_block_page(tmp_path):
    """需求文档不是源码，不影响页面准入。"""
    req_dir = tmp_path / "requirement-docs" / "sid"
    _mk(req_dir, "改造说明.docx")
    _manifest(req_dir, [("改造说明.docx", ROLE_REQUIREMENT)])

    assert page_source_conflict(req_dir, "订单列表.html") is None


# ── 3. HTML / Vue 交付口径分流 ──────────────────────────────────────────────


def _context(tmp_path: Path, name: str, role: str) -> str:
    req_dir = requirement_dir(tmp_path / "ws", "sid")
    _mk(req_dir, name)
    _manifest(req_dir, [(name, role)])
    text, _ = build_attachment_context(tmp_path / "ws", [name], session_id="sid")
    return text


def test_html_delivery_asks_for_single_file(tmp_path):
    text = _context(tmp_path, "订单列表.html", ROLE_SOURCE)

    assert "完整单文件" in text
    assert "保留原有 import" not in text


def test_vue_delivery_keeps_imports_instead_of_single_file(tmp_path):
    """存量会话（早先上传过 .vue）仍按组件源码交付，不受新上传白名单影响。"""
    text = _context(tmp_path, "订单列表.vue", ROLE_SOURCE)

    assert "完整组件源码" in text
    assert "保留原有 import" in text
    assert "完整单文件" not in text
    assert "完整可运行的单文件" not in text


# ── 4. 待改页面的类型白名单：只收 html / mhtml / 截图 ────────────────────────


def test_source_whitelist_accepts_mhtml_and_rejects_vue():
    from app.core.document_parser import is_supported_source

    assert is_supported_source("订单列表.html")
    assert is_supported_source("订单列表.mhtml")
    assert is_supported_source("订单列表.MHT")
    assert is_supported_source("订单列表.png")
    # .vue 已不在白名单：存量页面拿到的是线上页面，不是跑不起来的组件源码
    assert not is_supported_source("订单列表.vue")


def test_legacy_vue_still_counts_as_a_page(tmp_path):
    """白名单收紧了，但存量 .vue 仍是「一个待改页面」，否则再传一个 html 就成两页。"""
    req_dir = tmp_path / "requirement-docs" / "sid"
    _mk(req_dir, "订单列表.vue")
    _manifest(req_dir, [("订单列表.vue", ROLE_SOURCE)])

    assert page_source_conflict(req_dir, "新页面.html")


# ── 4. legacy 目录迁移不能丢角色 ────────────────────────────────────────────


def test_legacy_migration_merges_roles(tmp_path):
    cwd = tmp_path / "design-ws"
    cwd.mkdir()
    legacy = requirement_dir(cwd)  # 旧版：目录名 = 工作区名
    target = tmp_path / "target"
    _mk(legacy, "订单列表.html")
    _mk(legacy, "改造说明.docx")
    _manifest(
        legacy,
        [("订单列表.html", ROLE_SOURCE), ("改造说明.docx", ROLE_REQUIREMENT)],
    )

    adopt_legacy_req_dir(cwd, target)

    assert (target / "订单列表.html").is_file()
    assert "订单列表.html" in (target / "_uploaded.json").read_text(encoding="utf-8")
    # 关键：角色跟着文件一起搬，否则页面会被降级成需求文档
    assert read_upload_roles(target)["订单列表.html"] == ROLE_SOURCE
    # 全部搬完才删旧清单
    assert not (legacy / "_uploaded.json").exists()


def test_legacy_migration_target_role_wins_on_same_name(tmp_path):
    """同名文件保留目标版本，角色也必须跟目标走。"""
    cwd = tmp_path / "design-ws"
    cwd.mkdir()
    legacy = requirement_dir(cwd)
    target = tmp_path / "target"
    _mk(legacy, "page.html")
    _manifest(legacy, [("page.html", ROLE_SOURCE)])
    _mk(target, "page.html")
    _manifest(target, [("page.html", ROLE_REQUIREMENT)])

    adopt_legacy_req_dir(cwd, target)

    assert read_upload_roles(target).get("page.html") != ROLE_SOURCE
    assert "page.html" in (target / "_uploaded.json").read_text(encoding="utf-8")
