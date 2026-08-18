"""产物存储协议接口（镜像 service/app/storage/base.py）。

每轮对话产物（视频/文件）登记在 ``turn_artifacts`` 表中，通过
与 ``service/`` 相同的存储抽象读取，以便下载支持 Range 和 S3 预签名重定向。
"""

from pathlib import Path
from typing import BinaryIO, Protocol, runtime_checkable


@runtime_checkable
class ArtifactStorage(Protocol):
    """产物文件存储后端的抽象接口。"""

    def save(self, key: str, src: Path) -> str:
        """保存产物文件并返回其存储键。"""
        ...

    def open(self, key: str) -> tuple[BinaryIO, int]:
        """打开已存储的产物进行读取。返回 (文件对象, 大小)。"""
        ...

    def delete(self, key: str) -> None:
        """删除已存储的产物文件。"""
        ...

    def exists(self, key: str) -> bool:
        """检查已存储的产物是否存在。"""
        ...

    def presigned_url(self, key: str, expires: int = 3600) -> str | None:
        """返回限时下载 URL，如果不支持则返回 None。"""
        ...
