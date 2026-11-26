"""产物定位必须大小写不敏感：上传校验按 suffix.lower() 放行，定位也得认。

Real bug：用户传 `Page.VUE` 能上传、能改，但轮次定位不到产物 —— 表现为
「没有预览、不能下载、不能收藏」，而日志里只有一句 OutputNotFoundError。
"""

from __future__ import annotations

from pathlib import Path

from app.core.artifacts import locate_output_file


def _page(workspace: Path, name: str) -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    p = workspace / name
    p.write_text("<template><div/></template>", encoding="utf-8")
    return p


def test_marker_match_is_case_insensitive(tmp_path):
    page = _page(tmp_path, "Page.VUE")

    found = locate_output_file(
        "改好了。\n**输出文件：**`Page.VUE`", tmp_path, exts=("vue",)
    )

    assert found == page


def test_fallback_scan_is_case_insensitive(tmp_path):
    """没有输出标记时按扩展名兜底，也必须认大写。"""
    page = _page(tmp_path, "Page.VUE")

    found = locate_output_file("改好了，重点调整了头部。", tmp_path, exts=("vue",))

    assert found == page


def test_fallback_ignores_other_suffixes(tmp_path):
    """大小写放宽不能变成「什么都认」：.vuex 之类的文件仍要排除。"""
    _page(tmp_path, "Page.VUEX")

    try:
        locate_output_file("无标记", tmp_path, exts=("vue",))
    except Exception as exc:  # OutputNotFoundError
        assert "未找到" in str(exc)
    else:  # pragma: no cover - 兜底失败会给测试一个明确信号
        raise AssertionError("不应把 Page.VUEX 当作 .vue 产物")
