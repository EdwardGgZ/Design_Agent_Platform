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

    def open_range(
        self, key: str, start: int, end: int
    ) -> tuple[BinaryIO, int, str, int]:
        """打开已存储产物的一个字节区间 [start, end]（含端点）。

        返回 (流对象, 文件总字节数, Content-Range 头值, 本区间实际字节数)。
        切片由存储后端完成（S3 走 get_object(Range=...)、本地走 file.seek），
        调用方不得再对返回的流执行 seek —— 部分实现（S3 StreamingBody）
        不支持 seek，手动 seek 会抛异常并导致 StreamingResponse 已写
        Content-Length 头却 body 为空，触发「响应体长度与 Content-Length 不匹配」。
        """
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
