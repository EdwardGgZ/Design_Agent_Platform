"""MinIO 会话存档 —— 按技能类型分层的完整会话持久化。

职责
  - 保存/恢复完整会话数据（工作产物 + 对话轮次 + 元数据）
  - 委托 skills 模块处理类型感知的产物归档
  - 列出/删除用户（login_name）下的会话存档
  - 所有 MinIO SDK 调用通过 asyncio.to_thread 在线程池执行

存档布局（模块隔离：module = SkillConfig.workspace_base_name）

  {login_name}/{module}/{sid}/
    metadata.json         ← 元数据（login_name, sid, session_type, archived_at）
    turns.json            ← 对话轮次 JSON 数组
    project.tar.gz        ← design-taste-frontend（全工程）
    diagrams.tar.gz       ← drawio-skill（流程图 + 导出图）
    videos.zip            ← hyperframes（videos 目录）
    workspace.tar.gz      ← 旧格式兼容（未知类型回退读取）
    requirement-docs.tar.gz ← 需求文档（源文件 + Agent 解析 .md 全量）

读取时兼容旧格式 ``{login_name}/{sid}/``（无模块层）。

需求文档随会话一起持久化到 MinIO（backend 权威目录
``{workspace_root}/{module}/requirement-docs/{sid}/`` 打包上传）；恢复会话
时与工作产物一起 stage-in。宿主机不挂载工作区卷，容器重建不丢数据。
桶级生命周期规则（ILM）按 settings.session_archive_retention_days 过期
清理全部会话对象（项目产物 + 需求文档 + 快照 + 元数据），实现一月一清。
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
from minio.lifecycleconfig import (  # type: ignore[import-untyped]
    Expiration,
    LifecycleConfig,
    Rule,
)

from app.config import settings
from app.core.document_parser import (
    REQ_DIR_NAME,
    adopt_legacy_req_dir,
    collect_all_tar,
    extract_all_tar,
    requirement_dir,
)
from app.plugins.registry import get_skill_archiver

logger = logging.getLogger(__name__)

SessionArchiveMeta = dict  # 可 JSON 序列化的字典


def _module_for(session_type: str) -> str:
    """按会话类型解析技能模块目录名（SkillConfig.workspace_base_name）。

    未知类型回退 "workspace"，保证旧存档/未知技能仍可定位。
    """
    try:
        from app.plugins.registry import get_skill_config

        return get_skill_config(session_type).workspace_base_name
    except Exception:
        return "workspace"


class SessionStore:
    """会话存档管理器 —— MinIO 读写，全部在后台线程执行。"""

    def __init__(self) -> None:
        ep = settings.minio_endpoint
        if not ep:
            raise RuntimeError(
                "SessionStore 需要 MINIO_ENDPOINT；"
                "MinIO 是会话存档唯一权威源（warm_pool / container 均依赖），"
                "请设置该环境变量"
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
        """创建 MinIO Bucket（如不存在）并设置生命周期规则。"""
        try:
            if not self._client.bucket_exists(self._bucket):
                self._client.make_bucket(self._bucket)
                logger.info("已创建 MinIO Bucket: %s", self._bucket)
        except S3Error as exc:
            logger.warning("MinIO Bucket 检查失败（%s），继续运行", exc)
        self._ensure_lifecycle()

    def _ensure_lifecycle(self) -> None:
        """设置桶生命周期规则：会话存档超期自动清理（一月一清）。

        规则作用于整个 bucket（会话存档前缀为空时即为全桶）：对象自
        Last-Modified 起 N 天后过期删除 —— 覆盖项目产物 / 需求文档 /
        会话快照 / 元数据，实现「会话产物和上传文件一月一清」，无需
        常驻定时任务。retention=0 时不设置（永久保留，需自行清理）。
        """
        days = settings.session_archive_retention_days
        if not days or days <= 0:
            return
        try:
            config = LifecycleConfig(
                rules=[
                    Rule(
                        rule_id="session-archive-expire",
                        # 无 prefix = 全桶规则（新版 minio SDK 的 Rule 已移除
                        # prefix 参数，旧写法 TypeError 导致 ILM 静默失效）
                        status="Enabled",
                        expiration=Expiration(days=days),
                    )
                ]
            )
            self._client.set_bucket_lifecycle(self._bucket, config)
            logger.info(
                "已设置 MinIO 生命周期规则：对象 %d 天后过期清理（bucket=%s）",
                days, self._bucket,
            )
        except Exception as exc:
            logger.warning("设置 MinIO 生命周期规则失败（继续运行）: %s", exc)

    # ── Key 构建 ──────────────────────────────────────────────────────

    def _key(self, login_name: str, module: str, sid: str, *parts: str) -> str:
        base = f"{login_name}/{module}/{sid}"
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
        module = _module_for(session_type)
        base = f"{login_name}/{module}/{sid}"
        if self._prefix:
            base = f"{self._prefix}/{base}"
        prefix = base

        # 1. 按技能类型保存工作产物
        self._save_artifacts(login_name=login_name, sid=sid, session_type=session_type, prefix=prefix)

        # 1.5 需求文档（源文件 + 解析 .md）一并持久化
        self._save_requirement_docs(
            login_name=login_name, sid=sid, session_type=session_type, prefix=prefix,
        )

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
        session_type: Optional[str] = None,
        restore_workspace: bool = False,
        restore_dir: Optional[Path] = None,
    ) -> tuple[Optional[SessionArchiveMeta], Optional[list[dict]], bool]:
        """从 MinIO 加载会话存档。

        返回 (元数据字典, 对话轮次列表, 工作空间是否已恢复)。
        无存档时返回 (None, None, False)。

        默认仅读取元数据与轮次（预览语义，无写盘副作用）；
        ``restore_workspace=True`` 时才把产物归档解压到
        ``restore_dir``（缺省为 workspace_root/{module}/{sid}，注意应传
        会话的真实工作区目录 —— 路由 uuid 对应 workspace_root/{module}/{uuid}，
        而存档 key 用 derive session_id，两者不同）。

        ``session_type`` 用于按模块分层定位存档 key；给定后优先尝试
        ``{login}/{module}/{sid}/``，未命中回退旧格式 ``{login}/{sid}/``。
        """
        return await asyncio.to_thread(
            self._load_session_sync,
            login_name=login_name, sid=sid, session_type=session_type,
            restore_workspace=restore_workspace, restore_dir=restore_dir,
        )

    def _load_session_sync(
        self,
        *,
        login_name: str,
        sid: str,
        session_type: Optional[str] = None,
        restore_workspace: bool = False,
        restore_dir: Optional[Path] = None,
    ) -> tuple[Optional[SessionArchiveMeta], Optional[list[dict]], bool]:
        def _prefixed(base: str) -> str:
            return f"{self._prefix}/{base}" if self._prefix else base

        # 1. 元数据：优先带模块层的 key，回退旧格式（无模块层）
        candidates = [f"{login_name}/{_module_for(session_type)}/{sid}"] if session_type else []
        candidates.append(f"{login_name}/{sid}")
        prefix: Optional[str] = None
        meta: Optional[SessionArchiveMeta] = None
        for cand in candidates:
            try:
                resp = self._client.get_object(self._bucket, f"{_prefixed(cand)}/metadata.json")
                meta = json.loads(resp.read().decode("utf-8"))
                resp.close()
                resp.release_conn()
                prefix = cand
                break
            except S3Error:
                continue
        if prefix is None:
            logger.debug("会话 %s 无 metadata.json", sid)
            return None, None, False

        # 2. 对话轮次
        turns: Optional[list[dict]] = None
        try:
            resp = self._client.get_object(self._bucket, f"{_prefixed(prefix)}/turns.json")
            turns = json.loads(resp.read().decode("utf-8"))
            resp.close()
            resp.release_conn()
            logger.info("已加载 %d 轮对话: %s", len(turns) if turns else 0, sid)
        except S3Error:
            logger.debug("会话 %s 无 turns.json", sid)

        # 3. 按类型恢复工作产物（显式开启才写盘）
        workspace_restored = False
        if restore_workspace:
            st = meta.get("session_type", "unknown") if meta else "unknown"
            module = _module_for(st)
            workspace_dir = restore_dir or (self._workspace_root / module / sid)
            workspace_restored = self._restore_artifacts(
                login_name=login_name, sid=sid, session_type=st, module=module,
                workspace_dir=workspace_dir,
            )
            # 3.5 需求文档与项目一起 stage-in（backend 权威目录）
            self._restore_requirement_docs(
                login_name=login_name, sid=sid, module=module, workspace_dir=workspace_dir,
            )

        return meta, turns, workspace_restored

    # ── 列表 / 删除 ──────────────────────────────────────────────────

    async def list_sessions(self, login_name: str) -> list[SessionArchiveMeta]:
        """列出租户下所有已存档会话。"""
        return await asyncio.to_thread(self._list_sessions_sync, login_name)

    def _metadata_exists(self, prefix: str) -> bool:
        """探测 {prefix}metadata.json 是否存在。"""
        try:
            resp = self._client.get_object(self._bucket, f"{prefix}metadata.json")
            resp.close()
            resp.release_conn()
            return True
        except S3Error:
            return False

    def _append_meta(self, prefix: str, results: list[SessionArchiveMeta], seen: set[str]) -> None:
        """读取 {prefix}metadata.json 并追加（按 meta.sid 去重）。"""
        try:
            resp = self._client.get_object(self._bucket, f"{prefix}metadata.json")
            meta = json.loads(resp.read().decode("utf-8"))
            resp.close()
            resp.release_conn()
        except S3Error:
            return
        sid = meta.get("sid") or prefix.rstrip("/").rsplit("/", 1)[-1]
        if sid in seen:
            return
        seen.add(sid)
        results.append(meta)

    def _list_sessions_sync(self, login_name: str) -> list[SessionArchiveMeta]:
        """列出租户下所有已存档会话（兼容新旧两种布局）。

        新格式：{login}/{module}/{sid}/metadata.json（两层）
        旧格式：{login}/{sid}/metadata.json（一层）
        """
        prefix_str = f"{login_name}/"
        if self._prefix:
            prefix_str = f"{self._prefix}/{prefix_str}"
        prefix = prefix_str
        results: list[SessionArchiveMeta] = []
        seen: set[str] = set()
        try:
            for obj in self._client.list_objects(self._bucket, prefix=prefix, recursive=False):
                parts = obj.object_name.removeprefix(prefix).split("/")
                if not parts or not parts[0]:
                    continue
                first = parts[0]
                sub = f"{prefix}{first}/"
                # 旧格式：first 即 sid（该层直接有 metadata.json）
                if self._metadata_exists(sub):
                    self._append_meta(sub, results, seen)
                    continue
                # 新格式：first 为 module，再下一层才是 sid
                try:
                    for obj2 in self._client.list_objects(self._bucket, prefix=sub, recursive=False):
                        parts2 = obj2.object_name.removeprefix(sub).split("/")
                        if parts2 and parts2[0]:
                            self._append_meta(f"{sub}{parts2[0]}/", results, seen)
                except S3Error:
                    continue
        except S3Error as exc:
            logger.warning("列出会话失败（%s）: %s", login_name, exc)
        results.sort(key=lambda m: m.get("archived_at", ""), reverse=True)
        return results

    async def delete_session(
        self, login_name: str, sid: str, session_type: Optional[str] = None,
    ) -> None:
        """删除会话的所有 MinIO 对象（同时清理新格式与旧格式前缀）。"""
        await asyncio.to_thread(self._delete_session_sync, login_name, sid, session_type)

    def _delete_session_sync(
        self, login_name: str, sid: str, session_type: Optional[str] = None,
    ) -> None:
        prefixes: list[str] = []
        if session_type:
            prefixes.append(f"{login_name}/{_module_for(session_type)}/{sid}/")
        prefixes.append(f"{login_name}/{sid}/")  # 旧格式
        for prefix_str in prefixes:
            if self._prefix:
                prefix_str = f"{self._prefix}/{prefix_str}"
            self._delete_objects(prefix_str, sid)

    def _delete_objects(self, prefix: str, sid: str) -> None:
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
        workspace_dir = self._workspace_root / _module_for(session_type) / sid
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
        module: Optional[str] = None, workspace_dir: Optional[Path] = None,
    ) -> bool:
        """委托技能归档器恢复工作产物。返回 True 表示已恢复。"""
        module = module or _module_for(session_type)
        workspace_dir = workspace_dir or (self._workspace_root / module / sid)
        archiver_cls = get_skill_archiver(session_type)
        archive_name = archiver_cls.ARCHIVE_NAME

        if self._try_restore(login_name, sid, archive_name, workspace_dir, archiver_cls, module):
            return True

        # 未知类型：回退旧格式兼容
        if session_type not in ("design-taste-frontend", "drawio-skill", "hyperframes"):
            return self._try_restore_legacy(login_name, sid, workspace_dir, module)
        return False

    # ── 需求文档存档（requirement-docs.tar.gz，与项目一起 stage-in/out）──

    def _save_requirement_docs(
        self, *, login_name: str, sid: str, session_type: str, prefix: str,
    ) -> None:
        """打包 backend 权威目录的需求文档（源文件 + Agent 解析 .md）上传。"""
        module = _module_for(session_type)
        # sid 已是 derive 快照 id（与 upload_doc / resolve_req_dir 同源），
        # 直接定位 requirement-docs/{sid}，不可再传进 adopt_legacy_req_dir
        # 做二次 derive 哈希（否则会把 {uuid}-{h1} 搬走成 {uuid}-{h1}-{h2}）。
        req_dir = self._workspace_root / module / REQ_DIR_NAME / sid
        if not req_dir.is_dir() or not any(req_dir.iterdir()):
            return
        try:
            data = collect_all_tar(req_dir)
            if not data:
                return
            key = f"{prefix}/requirement-docs.tar.gz"
            self._client.put_object(
                self._bucket, key,
                BytesIO(data), length=len(data),
                content_type="application/gzip",
            )
            logger.info("已保存需求文档存档 (%d bytes): %s", len(data), key)
        except Exception as exc:
            logger.warning("保存需求文档存档失败（%s/%s）: %s", sid, session_type, exc)

    def _restore_requirement_docs(
        self, *, login_name: str, sid: str, module: str, workspace_dir: Path,
    ) -> bool:
        """把 requirement-docs.tar.gz 恢复到 backend 权威目录（与项目一起恢复）。"""
        # 显式指定 target=requirement-docs/{sid}，避免 workspace_dir 默认落到
        # {module}/{sid} 时被 adopt_legacy_req_dir 二次 derive 哈希。
        req_dir = adopt_legacy_req_dir(
            workspace_dir, target=requirement_dir(workspace_dir, session_id=sid),
        )
        candidates = [
            f"{login_name}/{module}/{sid}/requirement-docs.tar.gz",
            f"{login_name}/{sid}/requirement-docs.tar.gz",  # 旧格式
        ]
        for cand in candidates:
            key = f"{self._prefix}/{cand}" if self._prefix else cand
            try:
                resp = self._client.get_object(self._bucket, key)
                data = resp.read()
                resp.close()
                resp.release_conn()
                if data:
                    extract_all_tar(req_dir, data)
                    logger.info("已恢复需求文档: %s -> %s", cand, req_dir)
                    return True
            except S3Error:
                continue
            except Exception as exc:
                logger.warning("恢复需求文档失败（%s）: %s", cand, exc)
        return False

    def _try_restore(
        self, login_name: str, sid: str, archive_name: str,
        workspace_dir: Path, archiver_cls: type, module: str = "workspace",
    ) -> bool:
        """尝试从 MinIO 下载并解压指定归档（带模块层，回退旧格式）。"""
        candidates = [
            f"{login_name}/{module}/{sid}/{archive_name}",
            f"{login_name}/{sid}/{archive_name}",  # 旧格式
        ]
        for cand in candidates:
            key = f"{self._prefix}/{cand}" if self._prefix else cand
            try:
                resp = self._client.get_object(self._bucket, key)
                data = resp.read()
                resp.close()
                resp.release_conn()
                if data:
                    archiver_cls.extract_archive(data, workspace_dir)
                    logger.info("已恢复 %s 存档: %s", archive_name, sid)
                    return True
            except S3Error:
                continue
        return False

    def _try_restore_legacy(
        self, login_name: str, sid: str, workspace_dir: Path, module: str = "workspace",
    ) -> bool:
        """兼容旧格式: 尝试恢复 workspace.tar.gz（带模块层，回退旧格式）。"""
        candidates = [
            f"{login_name}/{module}/{sid}/workspace.tar.gz",
            f"{login_name}/{sid}/workspace.tar.gz",  # 旧格式
        ]
        for cand in candidates:
            key = f"{self._prefix}/{cand}" if self._prefix else cand
            try:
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
                continue
            except Exception as exc:
                logger.warning("恢复旧格式存档失败（%s）: %s", sid, exc)
        return False
