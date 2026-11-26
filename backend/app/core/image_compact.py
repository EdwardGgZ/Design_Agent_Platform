"""图片压缩：把用户上传的大图转成适合进模型请求体的 JPEG。

为什么需要：图片不走 read-document，而是 base64 直接塞进 `submit_line`，
再随会话历史每轮重发。原图 3MB 编码后 4MB，四张就 16MB，上游只会返回
「模型异常」且无法自动恢复（compact 按固定 3072 token/张估算，认为上下文
很宽裕，永不触发压缩）。压到长边 1600 + JPEG 后单张通常 200~400KB。

边界约定：
- **只压缩送进模型的那一份**。用户上传的原文件保持原样（`edit.md` 要求
  原件不覆盖，且模型需要细节时仍可按 source_path 读原图）。
- 小于 MIN_COMPACT_BYTES 的图不动，避免为小图引入无谓的有损转换。
- 压完不比原图明显小就返回 None（调用方用原图），不为 5% 的收益付出画质。
- 任何失败（Pillow 缺失、文件损坏、动图）一律返回 None，不阻塞轮次。
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import tempfile
import time
from pathlib import Path

log = logging.getLogger(__name__)

# 长边上限。1600 对 UI 截图足够看清结构与文案，再大只是徒增 token 与体积。
MAX_EDGE = 1600
# 质量阶梯：逐级下降直到落进 TARGET_BYTES。
JPEG_QUALITY_STEPS = (82, 70, 60)
# 压缩目标（单张）。四张合计约 4.8MB，base64 后 6.4MB，远低于常见上游限制。
TARGET_BYTES = 1_200_000
# 低于此体积不压：小图压了收益有限，反而有损。
MIN_COMPACT_BYTES = 512 * 1024
# 压完必须比原图小这么多才采用，否则保留原图（避免"压了但没小"却有损）。
MIN_GAIN_RATIO = 0.9

CACHE_DIR_NAME = "dap-image-cache"
_CACHE_MAX_FILES = 200
_SWEEP_INTERVAL_SECONDS = 3600

_last_sweep = 0.0


def compact_image_file(path: Path) -> tuple[bytes, str] | None:
    """把图片压成 JPEG 字节。

    返回 ``(jpeg_bytes, note)``；``None`` 表示「用原图」。
    note 仅用于日志（cache / encoded），不参与业务判断。
    """
    path = Path(path)
    try:
        st = path.stat()
    except OSError:
        return None
    if st.st_size < MIN_COMPACT_BYTES:
        return None
    # 动图不压：只取首帧会丢信息，且模型对动图本身也没有额外收益。
    if path.suffix.lower() == ".gif":
        return None

    cache = _cache_dir() / f"{_cache_key(path, st)}.jpg"
    if cache.is_file():
        try:
            return cache.read_bytes(), "cache"
        except OSError:
            pass

    data = _encode(path, st.st_size)
    if data is None:
        return None
    try:
        tmp = cache.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, cache)
    except OSError as exc:
        log.debug("图片压缩缓存写入失败 %s: %s", cache, exc)
    return data, "encoded"


def _encode(path: Path, original_size: int) -> bytes | None:
    try:
        from PIL import Image, ImageOps
    except Exception:  # Pillow 缺失时静默降级为原图
        log.debug("Pillow 不可用，图片按原样发送")
        return None

    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            # PNG 的透明通道转 JPEG 会变黑底，先合到白底上。
            if im.mode != "RGB":
                rgba = im.convert("RGBA")
                canvas = Image.new("RGB", rgba.size, (255, 255, 255))
                canvas.paste(rgba, mask=rgba.split()[-1])
                im = canvas
            else:
                im = im.copy()

            w, h = im.size
            longest = max(w, h)
            if longest > MAX_EDGE:
                scale = MAX_EDGE / longest
                im = im.resize(
                    (max(1, round(w * scale)), max(1, round(h * scale))),
                    Image.LANCZOS,
                )

            out = b""
            for quality in JPEG_QUALITY_STEPS:
                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=quality, optimize=True)
                out = buf.getvalue()
                if len(out) <= TARGET_BYTES:
                    break
    except Exception as exc:
        log.info("图片压缩失败，按原图发送 %s: %s", path.name, exc)
        return None

    if not out or len(out) >= original_size * MIN_GAIN_RATIO:
        return None
    return out


def _cache_key(path: Path, st: os.stat_result) -> str:
    raw = f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _cache_dir() -> Path:
    d = Path(tempfile.gettempdir()) / CACHE_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    _sweep(d)
    return d


def _sweep(d: Path) -> None:
    """缓存目录按数量收敛，避免长跑进程把 /tmp 撑满。"""
    global _last_sweep
    now = time.time()
    if now - _last_sweep < _SWEEP_INTERVAL_SECONDS:
        return
    _last_sweep = now
    try:
        files = [p for p in d.iterdir() if p.is_file()]
    except OSError:
        return
    if len(files) <= _CACHE_MAX_FILES:
        return
    files.sort(key=lambda p: p.stat().st_mtime)
    for p in files[: len(files) - _CACHE_MAX_FILES]:
        try:
            p.unlink()
        except OSError:
            pass
