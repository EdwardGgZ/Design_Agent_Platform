"""hyperframes 技能归档器 —— 全工作目录 tar.gz。"""

from __future__ import annotations

import logging
import tarfile
from io import BytesIO
from pathlib import Path

from app.core.document_parser import safe_extractall

log = logging.getLogger(__name__)


class HyperframesArchiver:
    """宣传视频设计技能的存档/恢复策略。

    存档: 整个工作空间打包为 project.tar.gz，排除 node_modules 等忽略项。
    恢复: 解压 project.tar.gz 到工作空间根目录。
    """

    ARCHIVE_NAME = "project.tar.gz"

    @classmethod
    def collect_files(cls, workspace_dir: Path, skip_patterns: set[str]) -> list[tuple[Path, str]]:
        """扫描工作空间，返回 (绝对路径, 归档内相对路径) 列表。

        skip_patterns 中普通条目按名字精确匹配，`*` 结尾条目（如 .git*）
        按前缀匹配；命中某级目录则其整棵子树一并排除（rglob 无法剪枝，
        故对相对路径每一级 parts 逐一比对）。
        """
        result: list[tuple[Path, str]] = []
        if not workspace_dir.exists():
            return result
        glob_patterns = {p.rstrip("*") for p in skip_patterns if p.endswith("*")}
        for item in sorted(workspace_dir.rglob("*")):
            parts = item.relative_to(workspace_dir).parts
            # 任意一级命中 skip（目录或文件名）即整体排除，含子树
            if any(part in skip_patterns or any(part.startswith(g) for g in glob_patterns) for part in parts):
                continue
            if item.is_file():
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
        """解压 tar.gz 数据到工作空间目录（安全解压，拒绝 Zip-Slip）。"""
        workspace_dir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=BytesIO(data), mode="r:gz") as tar:
            safe_extractall(tar, workspace_dir)
