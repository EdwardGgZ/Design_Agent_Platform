"""hyperframes 技能归档器 —— videos/ 目录 zip 压缩。"""

from __future__ import annotations

import logging
import zipfile
from io import BytesIO
from pathlib import Path

log = logging.getLogger(__name__)


class HyperframesArchiver:
    """宣传视频设计技能的存档/恢复策略。

    存档: videos/ 目录整体压缩为 videos.zip。
    恢复: 解压 videos.zip 到工作空间根目录。
    无 videos 目录或目录为空时自动跳过。
    """

    ARCHIVE_NAME = "videos.zip"

    @classmethod
    def collect_files(cls, workspace_dir: Path, skip_patterns: set[str] | None = None) -> list[tuple[Path, str]]:
        """扫描 videos/ 目录下所有文件。"""
        result: list[tuple[Path, str]] = []
        videos_dir = workspace_dir / "videos"
        if not videos_dir.exists():
            return result
        for item in sorted(videos_dir.rglob("*")):
            if item.is_file():
                arcname = str(item.relative_to(workspace_dir))
                result.append((item, arcname))
        return result

    @classmethod
    def create_archive(cls, files: list[tuple[Path, str]]) -> BytesIO:
        """打包为 zip，返回 BytesIO（position 在开头）。"""
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for abs_path, arcname in files:
                zf.write(str(abs_path), arcname=arcname)
        buf.seek(0)
        return buf

    @classmethod
    def extract_archive(cls, data: bytes, workspace_dir: Path) -> None:
        """解压 zip 数据到工作空间目录。"""
        workspace_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(BytesIO(data)) as zf:
            zf.extractall(path=str(workspace_dir))  # nosec B202
