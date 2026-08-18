"""MinIO 会话存档 —— 按技能类型分层的完整会话持久化。

职责
  - 保存/恢复完整会话数据（工作产物 + 对话轮次 + 元数据）
  - 委托 skills 模块处理类型感知的产物归档
  - 列出/删除用户（login_name）下的会话存档
  - 所有 MinIO SDK 调用通过 asyncio.to_thread 在线程池执行

存档布局

  {login_name}/{sid}/
    metadata.json         ← 元数据（login_name, sid, session_type, archived_at）
    turns.json            ← 对话轮次 JSON 数组
    project.tar.gz        ← design-taste-frontend（全工程）
    diagrams.tar.gz       ← drawio-skill（流程图 + 导出图）
    videos.zip            ← hyperframes（videos 目录）
    workspace.tar.gz      ← 旧格式兼容（未知类型回退读取）
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Optional

from minio import Minio  # type: ignore[import-untyped]
from minio.error import S3Error  # type: ignore[import-untyped]

from app.config import settings
from app.plugins.registry import get_skill_archiver

logger = logging.getLogger(__name__)

SessionArchiveMeta = dict  # 可 JSON 序列化的字典


class SessionStore:
    """会话存档管理器 —— MinIO 读写，全部在后台线程执行。"""

    def __init__(self) -> None:
        ep = settings.minio_endpoint
        if not ep:
            raise RuntimeError(
                "SessionStore 需要 MINIO_ENDPOINT；"
                "请设置环境变量或使用 session_runtime=process"
            )
        self._bucket = settings.session_minio_bucket
        self._prefix = settings.session_minio_prefix
        self._workspace_root = settings.workspace_root

        ak = settings.minio_access_key.get_secret_value() if settings.minio_access_key else ""
        sk = settings.minio_secret_key.get_secret_value() if settings.minio_secret_key else ""
        self._client = Minio(
            endpoint=ep,
            access_key=ak,
            secret_key=sk,
            secure=settings.minio_secure,
        )
        self._ensure_bucket()

    # ── Bucket 初始化 ─────────────────────────────────────────────────

    def _ensure_bucket(self) -> None:
        """创建 MinIO Bucket（如不存在）。"""
        try:
            if not self._client.bucket_exists(self._bucket):
                self._client.make_bucket(self._bucket)
                logger.info("已创建 MinIO Bucket: %s", self._bucket)
        except S3Error as exc:
            logger.warning("MinIO Bucket 检查失败（%s），继续运行", exc)

    # ── Key 构建 ──────────────────────────────────────────────────────

    def _key(self, login_name: str, sid: str, *parts: str) -> str:
        base = f"{login_name}/{sid}"
        if self._prefix:
            base = f"{self._prefix}/{base}"
        if parts:
            return f"{base}/{'/'.join(parts)}"
        return base

    # ── 保存 ──────────────────────────────────────────────────────────

    async def save_session(
        self, *, login_name: str, sid: str, session_type: str, turns: list[dict],
    ) -> str:
        """保存完整会话到 MinIO。返回对象 Key 前缀。"""
        return await asyncio.to_thread(
            self._save_session_sync,
            login_name=login_name, sid=sid, session_type=session_type, turns=turns,
        )

    def _save_session_sync(
        self, *, login_name: str, sid: str, session_type: str, turns: list[dict],
    ) -> str:
        base = f"{login_name}/{sid}"
        if self._prefix:
            base = f"{self._prefix}/{base}"
        prefix = base

        # 1. 按技能类型保存工作产物
        self._save_artifacts(login_name=login_name, sid=sid, session_type=session_type, prefix=prefix)

        # 2. 对话轮次
        try:
            turns_bytes = json.dumps(turns, ensure_ascii=False, indent=2, default=str).encode("utf-8")
            self._client.put_object(
                self._bucket, f"{prefix}/turns.json",
                BytesIO(turns_bytes), length=len(turns_bytes),
                content_type="application/json",
            )
            logger.info("已保存 %d 轮对话: %s", len(turns), sid)
        except Exception as exc:
            logger.warning("保存 turns.json 失败（%s）: %s", sid, exc)

        # 3. 元数据
        meta: SessionArchiveMeta = {
            "login_name": login_name,
            "sid": sid,
            "session_type": session_type,
            "turn_count": len(turns),
            "archived_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            meta_bytes = json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8")
            self._client.put_object(
                self._bucket, f"{prefix}/metadata.json",
                BytesIO(meta_bytes), length=len(meta_bytes),
                content_type="application/json",
            )
        except Exception as exc:
            logger.warning("保存 metadata.json 失败（%s）: %s", sid, exc)

        logger.info("会话 %s 已存档到 MinIO: %s", sid, prefix)
        return prefix

    # ── 加载 ──────────────────────────────────────────────────────────

    async def load_session(
        self,
        *,
        login_name: str,
        sid: str,
        restore_workspace: bool = False,
        restore_dir: Optional[Path] = None,
    ) -> tuple[Optional[SessionArchiveMeta], Optional[list[dict]], bool]:
        """从 MinIO 加载会话存档。

        返回 (元数据字典, 对话轮次列表, 工作空间是否已恢复)。
        无存档时返回 (None, None, False)。

        默认仅读取元数据与轮次（预览语义，无写盘副作用）；
        ``restore_workspace=True`` 时才把产物归档解压到
        ``restore_dir``（缺省为 workspace_root/{sid}，注意应传会话
        的真实工作区目录 —— 路由 uuid 对应 workspace_root/{uuid}，
        而存档 key 用 derive session_id，两者不同）。
        """
        return await asyncio.to_thread(
            self._load_session_sync,
            login_name=login_name, sid=sid,
            restore_workspace=restore_workspace, restore_dir=restore_dir,
        )

    def _load_session_sync(
        self,
        *,
        login_name: str,
        sid: str,
        restore_workspace: bool = False,
        restore_dir: Optional[Path] = None,
    ) -> tuple[Optional[SessionArchiveMeta], Optional[list[dict]], bool]:
        base = f"{login_name}/{sid}"
        if self._prefix:
            base = f"{self._prefix}/{base}"
        prefix = base

        # 1. 元数据（不存在则直接返回无存档）
        meta: Optional[SessionArchiveMeta] = None
        try:
            resp = self._client.get_object(self._bucket, f"{prefix}/metadata.json")
            meta = json.loads(resp.read().decode("utf-8"))
            resp.close()
            resp.release_conn()
        except S3Error:
            logger.debug("会话 %s 无 metadata.json", sid)
            return None, None, False

        # 2. 对话轮次
        turns: Optional[list[dict]] = None
        try:
            resp = self._client.get_object(self._bucket, f"{prefix}/turns.json")
            turns = json.loads(resp.read().decode("utf-8"))
            resp.close()
            resp.release_conn()
            logger.info("已加载 %d 轮对话: %s", len(turns) if turns else 0, sid)
        except S3Error:
            logger.debug("会话 %s 无 turns.json", sid)

        # 3. 按类型恢复工作产物（显式开启才写盘）
        workspace_restored = False
        if restore_workspace:
            session_type = meta.get("session_type", "unknown") if meta else "unknown"
            workspace_restored = self._restore_artifacts(
                login_name=login_name, sid=sid, session_type=session_type,
                workspace_dir=restore_dir or (self._workspace_root / sid),
            )

        return meta, turns, workspace_restored

    # ── 列表 / 删除 ──────────────────────────────────────────────────

    async def list_sessions(self, login_name: str) -> list[SessionArchiveMeta]:
        """列出租户下所有已存档会话。"""
        return await asyncio.to_thread(self._list_sessions_sync, login_name)

    def _list_sessions_sync(self, login_name: str) -> list[SessionArchiveMeta]:
        prefix_str = f"{login_name}/"
        if self._prefix:
            prefix_str = f"{self._prefix}/{prefix_str}"
        prefix = prefix_str
        results: list[SessionArchiveMeta] = []
        seen: set[str] = set()
        try:
            for obj in self._client.list_objects(self._bucket, prefix=prefix, recursive=False):
                parts = obj.object_name.removeprefix(prefix).split("/")
                if len(parts) >= 2:
                    sid = parts[0]
                    if sid and sid not in seen:
                        seen.add(sid)
                        try:
                            resp = self._client.get_object(self._bucket, f"{prefix}{sid}/metadata.json")
                            meta = json.loads(resp.read().decode("utf-8"))
                            resp.close()
                            resp.release_conn()
                            results.append(meta)
                        except S3Error:
                            continue
        except S3Error as exc:
            logger.warning("列出会话失败（%s）: %s", login_name, exc)
        results.sort(key=lambda m: m.get("archived_at", ""), reverse=True)
        return results

    async def delete_session(self, login_name: str, sid: str) -> None:
        """删除会话的所有 MinIO 对象。"""
        await asyncio.to_thread(self._delete_session_sync, login_name, sid)

    def _delete_session_sync(self, login_name: str, sid: str) -> None:
        prefix_str = f"{login_name}/{sid}/"
        if self._prefix:
            prefix_str = f"{self._prefix}/{prefix_str}"
        prefix = prefix_str
        try:
            objects = list(self._client.list_objects(self._bucket, prefix=prefix, recursive=True))
            if objects:
                # remove_objects 接收 DeleteObject 列表且为惰性生成器：
                # 必须消费迭代器才会真正发出删除请求，否则只列出
                # 对象不执行删除（存档残留）；传裸字符串会在消费时
                # 抛 'str' object has no attribute 'toxml'。
                from minio.deleteobjects import DeleteObject

                errors = self._client.remove_objects(
                    self._bucket,
                    [DeleteObject(obj.object_name) for obj in objects],
                )
                for err in errors:
                    if err:
                        logger.warning(
                            "删除对象失败 %s: %s", err.object_name, err.message
                        )
                logger.info("已删除会话 %s 的 %d 个 MinIO 对象", sid, len(objects))
        except S3Error as exc:
            logger.warning("删除会话 %s 的 MinIO 对象失败: %s", sid, exc)

    # ── 产物存档（委托 skills 模块）───────────────────────────────────

    def _save_artifacts(
        self, *, login_name: str, sid: str, session_type: str, prefix: str,
    ) -> None:
        """委托技能归档器保存工作产物。"""
        workspace_dir = self._workspace_root / sid
        if not workspace_dir.exists() or not any(workspace_dir.iterdir()):
            logger.info("会话 %s 工作空间为空，跳过产物存档", sid)
            return

        try:
            archiver_cls = get_skill_archiver(session_type)
            files = archiver_cls.collect_files(workspace_dir, set())
            if not files:
                logger.info("会话 %s（%s）无产物文件可归档", sid, session_type)
                return
            buf = archiver_cls.create_archive(files)
            key = f"{prefix}/{archiver_cls.ARCHIVE_NAME}"
            self._client.put_object(self._bucket, key, buf, length=buf.getbuffer().nbytes)
            logger.info("已保存 %s 存档 (%d 文件): %s（%d 字节）",
                        session_type, len(files), key, buf.getbuffer().nbytes)
        except Exception as exc:
            logger.warning("保存产物存档失败（%s/%s）: %s", sid, session_type, exc)

    # ── 产物恢复（委托 skills 模块）───────────────────────────────────

    def _restore_artifacts(
        self, *, login_name: str, sid: str, session_type: str,
        workspace_dir: Optional[Path] = None,
    ) -> bool:
        """委托技能归档器恢复工作产物。返回 True 表示已恢复。"""
        workspace_dir = workspace_dir or (self._workspace_root / sid)
        archiver_cls = get_skill_archiver(session_type)
        archive_name = archiver_cls.ARCHIVE_NAME

        if self._try_restore(login_name, sid, archive_name, workspace_dir, archiver_cls):
            return True

        # 未知类型：回退旧格式兼容
        if session_type not in ("design-taste-frontend", "drawio-skill", "hyperframes"):
            return self._try_restore_legacy(login_name, sid, workspace_dir)
        return False

    def _try_restore(
        self, login_name: str, sid: str, archive_name: str,
        workspace_dir: Path, archiver_cls: type,
    ) -> bool:
        """尝试从 MinIO 下载并解压指定归档。"""
        try:
            key = f"{self._prefix}/{login_name}/{sid}/{archive_name}" if self._prefix else f"{login_name}/{sid}/{archive_name}"
            resp = self._client.get_object(self._bucket, key)
            data = resp.read()
            resp.close()
            resp.release_conn()
            if data:
                archiver_cls.extract_archive(data, workspace_dir)
                logger.info("已恢复 %s 存档: %s", archive_name, sid)
                return True
        except S3Error:
            pass
        return False

    def _try_restore_legacy(self, login_name: str, sid: str, workspace_dir: Path) -> bool:
        """兼容旧格式: 尝试恢复 workspace.tar.gz。"""
        try:
            key = f"{self._prefix}/{login_name}/{sid}/workspace.tar.gz" if self._prefix else f"{login_name}/{sid}/workspace.tar.gz"
            resp = self._client.get_object(self._bucket, key)
            data = resp.read()
            resp.close()
            resp.release_conn()
            if data:
                from app.plugins.frontend import FrontendArchiver
                FrontendArchiver.extract_archive(data, workspace_dir)
                logger.info("已恢复旧格式存档: %s", sid)
                return True
        except S3Error:
            pass
        except Exception as exc:
            logger.warning("恢复旧格式存档失败（%s）: %s", sid, exc)
        return False
