"""S3 兼容的产物存储（镜像 service/app/storage/s3.py）。

与 ``service/`` 共用同一 bucket 进行读写。键布局 ``<session_id>/<turn_index>/<filename>``
保证会话产物与视频任务产物的命名空间分离。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import BinaryIO

from app.config import settings
from app.storage.local import LocalArtifactStorage

log = logging.getLogger(__name__)

try:
    import boto3
    from botocore.client import Config as BotoConfig
except Exception:  # pragma: no cover - boto3 是硬依赖但保持防御性
    boto3 = None
    BotoConfig = None


class S3ArtifactStorage:
    """将产物存储在 S3 兼容的 bucket 中。"""

    def __init__(self) -> None:
        if boto3 is None:  # pragma: no cover
            raise RuntimeError("S3 存储需要 boto3")
        self._bucket = settings.s3_bucket or "openharness"
        self._client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint,
            region_name=settings.s3_region or "us-east-1",
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key,
            config=BotoConfig(signature_version="s3v4", s3={"addressing_style": "path"}),
        )

    def save(self, key: str, src: Path) -> str:
        self._client.upload_file(str(src), self._bucket, key)
        return key

    def open(self, key: str) -> tuple[BinaryIO, int]:
        obj = self._client.get_object(Bucket=self._bucket, Key=key)
        body = obj["Body"]
        size = int(obj.get("ContentLength", 0))
        return body, size

    def open_range(
        self, key: str, start: int, end: int
    ) -> tuple[BinaryIO, int, str, int]:
        """服务端按字节区间切片（S3 原生 Range 支持）。

        用 get_object(Range=...) 让 S3 返回精确子流，并返回其声明的
        Content-Range / Content-Length，避免后端自行 seek（S3 StreamingBody
        不支持 seek）或手算长度导致与响应头不一致。
        """
        obj = self._client.get_object(
            Bucket=self._bucket, Key=key, Range=f"bytes={start}-{end}"
        )
        body = obj["Body"]
        total = int(obj["ContentRange"].split("/")[-1])
        content_range = obj["ContentRange"]  # 形如 bytes 0-99/1000
        sent = int(obj.get("ContentLength", end - start + 1))
        return body, total, content_range, sent

    def delete(self, key: str) -> None:
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key)
        except Exception:
            pass

    def delete_prefix(self, prefix: str) -> None:
        """删除某个 key 前缀下的所有对象（如会话归档目录）。"""
        try:
            paginator = self._client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix):
                for obj in page.get("Contents", []):
                    self._client.delete_object(Bucket=self._bucket, Key=obj["Key"])
        except Exception:
            pass

    def copy(self, src_key: str, dst_key: str) -> None:
        """在同一 bucket 内深拷贝产物对象（供只读克隆使用，使克隆拥有独立可 GC 的副本）。"""
        self._client.copy_object(
            Bucket=self._bucket,
            Key=dst_key,
            CopySource={"Bucket": self._bucket, "Key": src_key},
        )

    def exists(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self._bucket, Key=key)
            return True
        except Exception:
            return False

    def presigned_url(self, key: str, expires: int = 3600) -> str | None:
        try:
            return self._client.generate_presigned_url(
                "get_object",
                Params={"Bucket": self._bucket, "Key": key},
                ExpiresIn=expires,
            )
        except Exception:
            return None


# 按类型缓存的实例（SS-13）。
_storage_cache: dict[str, "LocalArtifactStorage | S3ArtifactStorage"] = {}


def storage_for_kind(kind: str) -> LocalArtifactStorage | S3ArtifactStorage:
    """按类型选择存储后端（镜像 service/app/deps.py）。

    按类型缓存实例（SS-13），使重复的产物操作复用同一个 boto3 客户端，
    而不是每次调用都重新初始化。
    """
    cached = _storage_cache.get(kind)
    if cached is not None:
        return cached
    storage: LocalArtifactStorage | S3ArtifactStorage
    if kind == "s3":
        storage = S3ArtifactStorage()
    else:
        storage = LocalArtifactStorage()
    _storage_cache[kind] = storage
    return storage


def reset_storage_cache() -> None:
    """清除缓存的存储实例（供测试 / settings 重载使用）。"""
    _storage_cache.clear()


def get_storage() -> LocalArtifactStorage | S3ArtifactStorage:
    """返回配置的产物存储后端。"""
    return storage_for_kind(settings.storage_kind)
