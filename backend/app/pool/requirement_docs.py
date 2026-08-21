"""需求文档跨容器同步 —— backend 权威存储 → 会话容器私有副本。

隔离原则：需求文档的**运行时副本只存在于对应会话所在的池容器**私有层
（``{workspace_root}/{module}/requirement-docs/{sid}/``，工作区之外）；池容器
不共享工作区卷，其他容器在文件系统层面不可见。backend 侧维护权威副本
（容器可写层，持久化依赖 MinIO 会话存档 requirement-docs.tar.gz），通过
容器控制端口同步：

  - push（源文件，backend → 容器）：每次对话轮次提交时全量覆盖容器内源文件
  - pull（.md，容器 → backend）：提交前把 Agent 最新解析产物同步回来，
    供 build_requirement_context 注入，避免重复解析

持久化与自愈：会话存档时需求文档随项目一起打包上传 MinIO
（requirement-docs.tar.gz，见 app.store.session / app.pool.agent）；backend
权威目录缺失（如容器重建后挂载卷已移除）时 reconcile 自动从 MinIO 拉回。

本地进程模式（非预暖池）backend 与 oh 子进程同机共享 /workspaces，
无需同步（warm_pool_index 为 None 时自动跳过）。
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

import aiohttp

from app.core.document_parser import (
    collect_md_tar,
    collect_sources_tar,
    replace_md_from_tar,
    replace_sources_from_tar,
    requirement_dir,
)
from app.plugins.registry import get_skill_config
from app.schemas import SessionType

log = logging.getLogger(__name__)


def _module_of(live: Any) -> str:
    """解析会话技能模块名（与容器内 _workspace_module 同源，保持一致）。"""
    st = getattr(live, "session_type", None) or SessionType.DESIGN_TASTE_FRONTEND
    try:
        return get_skill_config(st).workspace_base_name
    except Exception:
        return "workspace"


async def _pull_md_tar(slot: Any) -> bytes | None:
    """从会话容器拉取 .md 解析产物（tar.gz）；失败返回 None（容错）。"""
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.get(
                f"{slot.control_url}/requirement-docs",
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                if resp.status != 200:
                    log.warning("拉取需求文档解析产物失败：HTTP %s", resp.status)
                    return None
                return await resp.read()
    except Exception as exc:
        log.warning("拉取需求文档解析产物异常（忽略）：%s", exc)
        return None


async def _push_sources(slot: Any, tar_bytes: bytes) -> None:
    """推送源文件快照（tar.gz）到会话容器；失败仅记日志（容错）。"""
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.post(
                f"{slot.control_url}/requirement-docs/sync",
                data=tar_bytes,
                headers={"Content-Type": "application/gzip"},
                timeout=aiohttp.ClientTimeout(total=60),
            ) as resp:
                if resp.status != 200:
                    log.warning("推送需求文档源文件失败：HTTP %s", resp.status)
    except Exception as exc:
        log.warning("推送需求文档源文件异常（忽略）：%s", exc)


async def _self_heal_from_minio(live: Any, module: str, req_dir: Path) -> bool:
    """backend 权威目录缺失/为空时，从 MinIO 会话存档拉回需求文档。

    放弃宿主机挂载后，backend 容器重建会丢失 /workspaces 可写层；会话存档
    里的 requirement-docs.tar.gz 是需求文档唯一持久化副本，此处作为自愈
    入口（仅当目录不存在或为空时触发，避免覆盖既有内容）。
    """
    login = getattr(live, "login_name", None) or getattr(live, "tenant_id", None)
    sid = str(getattr(live, "sid", ""))
    if not login or not sid:
        return False
    try:
        from minio import Minio  # type: ignore[import-untyped]
        from minio.error import S3Error  # type: ignore[import-untyped]

        from app.config import settings
        from app.core.document_parser import extract_all_tar

        ak = settings.minio_access_key.get_secret_value() if settings.minio_access_key else ""
        sk = settings.minio_secret_key.get_secret_value() if settings.minio_secret_key else ""
        client = Minio(
            endpoint=settings.minio_endpoint,
            access_key=ak,
            secret_key=sk,
            secure=settings.minio_secure,
        )
        key = f"{login}/{module}/{sid}/requirement-docs.tar.gz"
        if settings.session_minio_prefix:
            key = f"{settings.session_minio_prefix}/{key}"
        resp = client.get_object(settings.session_minio_bucket, key)
        data = resp.read()
        resp.close()
        resp.release_conn()
        if data:
            await asyncio.to_thread(extract_all_tar, req_dir, data)
            log.info("自愈：从 MinIO 恢复需求文档 → %s（%d bytes）", req_dir, len(data))
            return True
        log.info("自愈：会话 %s 无需求文档存档", sid)
        return False
    except S3Error:
        log.info("自愈：会话 %s 无需求文档存档（S3 未命中）", sid)
        return False
    except Exception as exc:
        log.warning("自愈恢复需求文档失败（忽略）: %s", exc)
        return False


async def reconcile_requirement_docs(live: Any) -> None:
    """提交轮次前把需求文档与对应会话容器对齐（仅预暖池会话；失败容错）。

    流程：
      0. 自愈：backend 权威目录缺失/为空时先从 MinIO 拉回需求文档；
      1. pull：容器内 Agent 生成的 .md 解析产物 → backend 权威目录；
      2. push：backend 权威目录中的源文件 → 容器（全量覆盖容器内源文件，
         容器内 .md 保留）。

    完成后 build_requirement_context 可读到最新解析内容；任一步失败只记
    日志，不阻塞对话轮次（回退为未解析提示）。
    """
    warm_idx = getattr(live, "warm_pool_index", None)
    if warm_idx is None:
        return  # 本地进程模式：同机共享文件系统，无需同步
    try:
        from app.pool.manager import PoolSlotState, get_warm_pool

        warm = await get_warm_pool()
        slot = warm.get_slot(warm_idx)
        if (
            slot is None
            or slot.state != PoolSlotState.ACTIVE
            or slot.session_id != str(getattr(live, "sid", ""))
        ):
            log.warning(
                "需求文档同步跳过：槽位 %s 状态 %s（需 ACTIVE 且会话匹配）",
                warm_idx, getattr(slot, "state", None),
            )
            return
        module = _module_of(live)
        req_dir = requirement_dir(Path(live.cwd))
        if not req_dir.is_dir() or not any(req_dir.iterdir()):
            # 自愈：backend 权威目录为空（容器重建 / 新 backend），先从 MinIO
            # 拉回需求文档；拉回失败则说明该会话确实没有需求文档。
            await _self_heal_from_minio(live, module, req_dir)
            if not req_dir.is_dir():
                return  # 该会话尚无需求文档
        # 1) pull：容器 .md → backend（Agent 本轮/前轮写的解析产物）
        md_tar = await _pull_md_tar(slot)
        if md_tar is not None:
            await asyncio.to_thread(replace_md_from_tar, req_dir, md_tar)
        # 2) push：backend 源文件 → 容器（覆盖容器内源文件，清残留）
        src_tar = await asyncio.to_thread(collect_sources_tar, req_dir)
        await _push_sources(slot, src_tar)
    except Exception as exc:
        log.warning("需求文档同步失败（忽略，回退原逻辑）：%s", exc)
