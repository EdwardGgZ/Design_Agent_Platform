"""design-taste-frontend 技能归档器 —— 全工程 tar.gz。"""

from __future__ import annotations

import logging
import tarfile
from io import BytesIO
from pathlib import Path

log = logging.getLogger(__name__)


class FrontendArchiver:
    """前端页面设计技能的存档/恢复策略。

    存档: 整个工作空间打包为 project.tar.gz，排除 node_modules 等。
    恢复: 解压 project.tar.gz 到工作空间根目录。
    兼容: project.tar.gz 缺失时回退读取 workspace.tar.gz 格式。
    """

    ARCHIVE_NAME = "project.tar.gz"
    LEGACY_NAME = "workspace.tar.gz"

    @classmethod
    def collect_files(cls, workspace_dir: Path, skip_patterns: set[str]) -> list[tuple[Path, str]]:
        """扫描工作空间，返回 (绝对路径, 归档内相对路径) 列表。"""
        result: list[tuple[Path, str]] = []
        if not workspace_dir.exists():
            return result
        for item in sorted(workspace_dir.rglob("*")):
            if item.name in skip_patterns:
                continue
            # 跳过以 skip 前缀开头的文件（如 .git*）
            if any(item.name.startswith(p.replace("*", "")) for p in skip_patterns if p.endswith("*")):
                continue
            arcname = str(item.relative_to(workspace_dir))
            result.append((item, arcname))
        return result

    @classmethod
    def create_archive(cls, files: list[tuple[Path, str]]) -> BytesIO:
        """将文件列表打包为 tar.gz，返回 BytesIO（position 在开头）。"""
        buf = BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for abs_path, arcname in files:
                tar.add(str(abs_path), arcname=arcname, recursive=False)
        buf.seek(0)
        return buf

    @classmethod
    def extract_archive(cls, data: bytes, workspace_dir: Path) -> None:
        """解压 tar.gz 数据到工作空间目录。"""
        workspace_dir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=BytesIO(data), mode="r:gz") as tar:
            tar.extractall(path=str(workspace_dir))  # nosec B202
