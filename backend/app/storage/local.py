"""本地文件系统产物存储（共享卷 / NFS）。

镜像 ``service/app/storage/local.py``。产物按 ``<session_id>/<turn_index>/<filename>``
存放在配置的 artifact_dir 下。
"""

import shutil
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from app.config import settings


def _safe_key(key: str) -> str:
    """校验存储键不会逃出根目录：拒绝绝对路径与 ``..`` 段。

    纵深防御：键由会话 / 轮次 / 文件名派生，其中文件名来自 Agent 生成的
    产物名；一旦上游出现未净化的输入，直接 ``self._root / key`` 就能读写或
    删除根目录之外的路径。
    """
    p = PurePosixPath(str(key))
    if p.is_absolute() or ".." in p.parts:
        raise ValueError(f"非法存储键: {key!r}")
    return key


class LocalArtifactStorage:
    """将产物存储在由共享卷或 NFS 挂载的本地目录中。"""

    def __init__(self, root: Path | None = None) -> None:
        self._root = root or settings.artifact_dir
        self._root.mkdir(parents=True, exist_ok=True)

    def save(self, key: str, src: Path) -> str:
        key = _safe_key(key)
        dst = self._root / key
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(src), str(dst))
        return key

    def open(self, key: str) -> tuple[BinaryIO, int]:
        key = _safe_key(key)
        path = self._root / key
        if not path.exists():
            raise FileNotFoundError(f"产物未找到: {key}")
        size = path.stat().st_size
        return open(path, "rb"), size  # noqa: SIM115

    def open_range(
        self, key: str, start: int, end: int
    ) -> tuple[BinaryIO, int, str, int]:
        """本地文件按字节区间切片（本地句柄支持 seek）。"""
        key = _safe_key(key)
        path = self._root / key
        if not path.exists():
            raise FileNotFoundError(f"产物未找到: {key}")
        total = path.stat().st_size
        end = min(end, total - 1)
        f = open(path, "rb")  # noqa: SIM115
        f.seek(start)
        content_range = f"bytes {start}-{end}/{total}"
        return f, total, content_range, end - start + 1

    def delete(self, key: str) -> None:
        key = _safe_key(key)
        path = self._root / key
        if path.exists():
            path.unlink()

    def copy(self, src_key: str, dst_key: str) -> None:
        """将产物对象深拷贝到新键（供只读克隆使用，使克隆拥有源字节的独立可 GC 副本）。"""
        src_key = _safe_key(src_key)
        dst_key = _safe_key(dst_key)
        src = self._root / src_key
        if not src.exists():
            raise FileNotFoundError(f"产物未找到: {src_key}")
        dst = self._root / dst_key
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(src), str(dst))

    def exists(self, key: str) -> bool:
        return (self._root / _safe_key(key)).exists()

    def presigned_url(self, key: str, expires: int = 3600) -> str | None:
        return None
