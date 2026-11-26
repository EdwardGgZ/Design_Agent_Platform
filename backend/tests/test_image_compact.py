"""图片压缩与上传上限：守住「图片以 base64 直接进模型」这条链路。

回归背景：四张 >3MB 的图片会让上游返回「模型异常」且无法恢复 —— 图片经
base64 膨胀 1.33 倍、随会话历史每轮重发，而 compact 按固定 3072 token/张
估算上下文，认为很宽裕、永不触发兜底。这里锁两条防线：

1. 上传上限：图片 5MB（文档仍是 10MB），在源头挡住极端单图；
2. 进模型前压缩：大图压成长边 ≤1600 的 JPEG，原件不动、source_path 仍指原图。
"""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest

pytest.importorskip("PIL")
from PIL import Image

from app.core.document_parser import (
    MAX_IMAGE_UPLOAD_SIZE,
    MAX_UPLOAD_SIZE,
    is_supported_image,
)
from app.core.image_compact import MAX_EDGE, compact_image_file


def _noise_png(path: Path, size: tuple[int, int]) -> Path:
    """随机像素 PNG：压缩率低，用来模拟真实的大截图。"""
    w, h = size
    Image.frombytes("RGB", size, os.urandom(w * h * 3)).save(path, format="PNG")
    return path


def test_image_limit_is_stricter_than_doc_limit():
    assert MAX_IMAGE_UPLOAD_SIZE == 5 * 1024 * 1024
    assert MAX_IMAGE_UPLOAD_SIZE < MAX_UPLOAD_SIZE


def test_png_and_jpg_take_the_image_limit():
    """上限按扩展名选分支：png/jpg 走 5MB，pdf/vue 走 10MB。"""
    assert is_supported_image("订单列表.png")
    assert is_supported_image("shot.JPG")
    assert not is_supported_image("改造说明.pdf")
    assert not is_supported_image("页面.vue")


def test_large_screenshot_shrinks_and_caps_long_edge(tmp_path):
    src = _noise_png(tmp_path / "big.png", (2400, 1500))
    original = src.stat().st_size
    assert original > MAX_IMAGE_UPLOAD_SIZE * 0.8, "样本要足够大才算回归"

    result = compact_image_file(src)
    assert result is not None
    payload, note = result
    assert note in ("encoded", "cache")
    assert len(payload) < original * 0.5

    decoded = Image.open(io.BytesIO(payload))
    assert decoded.format == "JPEG"
    assert max(decoded.size) <= MAX_EDGE


def test_transparent_png_is_flattened_to_white(tmp_path):
    """透明通道转 JPEG 会变黑底，必须先合到白底再编码。"""
    w, h = 1200, 1200
    src = tmp_path / "alpha.png"
    Image.frombytes("RGBA", (w, h), os.urandom(w * h * 4)).save(src, format="PNG")

    result = compact_image_file(src)
    assert result is not None
    decoded = Image.open(io.BytesIO(result[0]))
    assert decoded.mode == "RGB"


def test_small_image_is_sent_as_is(tmp_path):
    src = tmp_path / "small.png"
    Image.new("RGB", (320, 240), "white").save(src, format="PNG")
    assert compact_image_file(src) is None


def test_second_call_hits_cache(tmp_path):
    src = _noise_png(tmp_path / "cache.png", (1600, 1200))
    first = compact_image_file(src)
    second = compact_image_file(src)
    assert first is not None and second is not None
    assert second[1] == "cache"
    assert first[0] == second[0]


def test_missing_pillow_falls_back_to_original(tmp_path, monkeypatch):
    """Pillow 不可用时不能报错：压缩是优化项，缺了就当原图发（上限仍生效）。"""
    import sys

    src = _noise_png(tmp_path / "no-pillow.png", (1600, 1200))
    monkeypatch.setitem(sys.modules, "PIL", None)
    assert compact_image_file(src) is None


def test_gif_is_never_recompacted(tmp_path):
    """动图只取首帧会丢信息，直接按原图发送（体积由上传上限兜住）。"""
    src = tmp_path / "anim.gif"
    frames = [Image.frombytes("RGB", (400, 400), os.urandom(400 * 400 * 3)) for _ in range(8)]
    frames[0].save(src, format="GIF", save_all=True, append_images=frames[1:])
    if src.stat().st_size < 512 * 1024:
        pytest.skip("样本不足以触发压缩分支")
    assert compact_image_file(src) is None
