"""按轮对话产物定位 —— 输出标记 / 扩展名探测 + ffprobe 视频元数据。

产物类型由会话类型决定（design-taste-frontend→html、drawio→svg/png、
视频类→mp4）；复用 service/ 的产物定位逻辑，确保会话产物与任务产物的
注册方式一致。
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path
from subprocess import PIPE, run


class OutputNotFoundError(Exception):
    """无法定位轮次输出文件时抛出。"""


@dataclass
class ArtifactMeta:
    """产物元信息（视频含时长/分辨率/帧率；非视频产物仅记录文件大小）"""
    duration_seconds: float | None = None
    resolution: str | None = None
    fps: int | None = None
    file_size_bytes: int | None = None


# 会话类型 → 预览产物扩展名（与前端 AgentRegistry.artifactMediaTypes 对齐）：
# ui-prototype→text/html、drawio→image/svg+xml、video→video/mp4。
# 硬编码 mp4 会让 html/svg 产物永远定位不到，has_artifact 恒 false（无预览）。
SESSION_ARTIFACT_EXTS: dict[str, tuple[str, ...]] = {
    "design-taste-frontend": ("html",),
    "drawio": ("svg", "png"),
}

# ffprobe 可探测元数据的视频类扩展名；其余类型（html/svg/png 等）不做视频探测
VIDEO_EXTS = (".mp4", ".webm", ".mov", ".mkv")


def artifact_exts(session_type: str | None) -> tuple[str, ...]:
    """按会话类型返回产物扩展名（默认 mp4，用于视频类技能）。"""
    if not session_type:
        return ("mp4",)
    return SESSION_ARTIFACT_EXTS.get(session_type, ("mp4",))


def saved_copy_key(conversation_id, turn_index: int, filename: str | None) -> str:
    """收藏深拷贝的存储键：artifact/{sid}/{turn_index}/{filename}。

    收藏文件独立于会话产物目录（{module}/{sid}/{turn_index}/...），使其在
    会话产物被裁剪/清理、MinIO 存档被 ILM 过期后仍可访问。路径由轮次派生
    （一轮一产物），无需在收藏记录中单独存储。
    """
    return f"artifact/{conversation_id}/{turn_index}/{filename or turn_index}"


def _ext_pattern(ext: str) -> re.Pattern[str]:
    """构建匹配单种扩展名的输出标记正则。"""
    return re.compile(rf"\*\*输出文件[:：]\*\*\s*`([^`]+\.{ext})`")


_PATTERN_BUILDERS = (
    lambda ext: _ext_pattern(ext),  # 中文 **输出文件** → `xxx.ext`
    lambda ext: re.compile(rf"\*\*[Oo]utput[:：]\*\*\s*`([^`]+\.{ext})`"),
    lambda ext: re.compile(rf"[Oo]utput\s+file[:：]\s*`?([^\s`]+\.{ext})`?"),
)


def locate_output_file(
    stdout: str,
    workspace: Path,
    exts: tuple[str, ...] = ("mp4",),
    extra_roots: tuple[Path, ...] = (),
) -> Path:
    """从 turn stdout 文本中查找输出文件路径（支持多种扩展名）。

    extra_roots 为额外搜索根（如 oh 的 project session dir）：产物实际落在
    oh 的工作目录（cwd + sha1 后缀，见 runtime/factory.derive_session_id），
    而非传给 oh 的 --cwd；只扫 workspace 会定位失败（无产物预览）。

    优先级：
      1. 输出标记正则匹配（**输出文件** / **Output** / Output file）
      2. workspace（含 extra_roots）下最近修改的匹配扩展名文件
    无匹配时抛出 OutputNotFoundError。
    """
    roots = [workspace.resolve(), *(r.resolve() for r in extra_roots)]
    patterns = [
        builder(ext) for ext in exts for builder in _PATTERN_BUILDERS
    ]
    for pattern in patterns:
        m = pattern.search(stdout)
        if m:
            candidate = Path(m.group(1))
            if not candidate.is_absolute():
                candidate = workspace / candidate
            try:
                resolved = candidate.resolve()
                if not any(resolved.is_relative_to(r) for r in roots):
                    continue
            except OSError:
                continue
            if candidate.exists():
                return candidate
    # 兜底：按扩展名取最新文件（含 oh 实际工作目录）
    globs = [f"*.{ext}" for ext in exts]
    matches = sorted(
        (p for root in roots for g in globs for p in root.rglob(g)),
        key=lambda p: p.stat().st_mtime, reverse=True,
    )
    if matches:
        return matches[0]
    raise OutputNotFoundError(f"工作空间 {workspace} 中未找到 {exts} 输出")


def probe_output(path: Path) -> ArtifactMeta:
    """探测产物元数据：视频类扩展名走 ffprobe，其余类型仅返回文件大小。"""
    meta = ArtifactMeta(file_size_bytes=path.stat().st_size if path.exists() else None)
    if path.suffix.lower() not in VIDEO_EXTS:
        return meta
    try:
        result = run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_format", "-show_streams", str(path)],
            stdout=PIPE, stderr=PIPE, text=True, timeout=30,
        )
        if result.returncode != 0:
            return meta
        data = json.loads(result.stdout)
        fmt = data.get("format", {})
        if "duration" in fmt:
            meta.duration_seconds = round(float(fmt["duration"]), 3)
        for stream in data.get("streams", []):
            if stream.get("codec_type") == "video":
                w = stream.get("width")
                h = stream.get("height")
                if w and h:
                    meta.resolution = f"{w}x{h}"
                rfr = stream.get("r_frame_rate", "")
                if "/" in rfr:
                    num, den = rfr.split("/", 1)
                    if int(den) != 0:
                        meta.fps = round(int(num) / int(den))
                break
    except (FileNotFoundError, json.JSONDecodeError, OSError, ValueError):
        pass
    return meta


async def probe_output_async(path: Path) -> ArtifactMeta:
    """异步封装 probe_output（将阻塞 ffprobe 调用卸载到默认执行器）。"""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, probe_output, path)
