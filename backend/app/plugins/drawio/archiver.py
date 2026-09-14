"""drawio-skill 技能归档器 —— 仅 .drawio / .png / .svg。"""

from __future__ import annotations

import logging
import tarfile
from io import BytesIO
from pathlib import Path

from app.core.document_parser import safe_extractall

log = logging.getLogger(__name__)


class DrawioArchiver:
    """流程图设计技能的存档/恢复策略。

    存档: 工作空间中只有 .drawio / .png / .svg 文件打包为 diagrams.tar.gz。
    恢复: 解压 diagrams.tar.gz 到工作空间根目录。
    """

    ARCHIVE_NAME = "diagrams.tar.gz"
    DIAGRAM_EXTS = (".drawio", ".png", ".svg")

    @classmethod
    def collect_files(cls, workspace_dir: Path, skip_patterns: set[str] | None = None) -> list[tuple[Path, str]]:
        """扫描工作空间中所有流程图相关文件。"""
        result: list[tuple[Path, str]] = []
        if not workspace_dir.exists():
            return result
        diagram_files: list[Path] = []
        for ext in ("*.drawio", "*.png", "*.svg"):
            diagram_files.extend(workspace_dir.rglob(ext))
        for item in sorted(diagram_files):
            arcname = str(item.relative_to(workspace_dir))
            result.append((item, arcname))
        return result

    @classmethod
    def create_archive(cls, files: list[tuple[Path, str]]) -> BytesIO:
        """打包为 tar.gz，返回 BytesIO（position 在开头）。"""
        buf = BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for abs_path, arcname in files:
                tar.add(str(abs_path), arcname=arcname, recursive=False)
        buf.seek(0)
        return buf

    @classmethod
    def extract_archive(cls, data: bytes, workspace_dir: Path) -> None:
        """解压 tar.gz 数据到工作空间（安全解压，拒绝 Zip-Slip）。"""
        workspace_dir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=BytesIO(data), mode="r:gz") as tar:
            safe_extractall(tar, workspace_dir)
