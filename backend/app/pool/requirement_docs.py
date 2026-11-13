"""需求文档跨容器同步 —— backend 权威存储 → 会话容器私有副本。

隔离原则：需求文档的**运行时副本只存在于对应会话所在的池容器**私有层
（``{workspace_root}/{module}/requirement-docs/{sid}/``，工作区之外）；池容器
不共享工作区卷，其他容器在文件系统层面不可见。backend 侧维护权威副本
（容器可写层，持久化依赖 MinIO 会话存档 requirement-docs.tar.gz），通过
容器控制端口同步：

  - push（全量镜像，backend → 容器）：每次上传/对话轮次提交前，把 backend
    目录（源文件 + .md + 上传清单 _uploaded.json）整体推给容器，容器先清空
    再解压 → 文件数量与 .md 集合都与 backend 完全一致，不会残留上一份快照
  - pull（.md，容器 → backend）：提交前把 Agent 最新解析产物同步回来，
    供 build_requirement_context 注入，避免重复解析；只接受仍有同名源文件
    的条目（源文件已被淘汰的孤儿 .md 丢弃，不再回流）

持久化与自愈：会话存档时需求文档随项目一起打包上传 MinIO
（requirement-docs.tar.gz，见 app.store.session / app.pool.agent）；backend
权威目录缺失（如容器重建后挂载卷已移除）时 reconcile 自动从 MinIO 拉回。

本地进程模式（非预暖池）backend 与 oh 子进程同机共享 /workspaces，
无需同步（warm_pool_index 为 None 时自动跳过）。
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path
from typing import Any

import aiohttp

from app.core.document_parser import (
    collect_all_tar,
    replace_md_from_tar,
    requirement_dir,
    source_files,
)
from app.plugins.registry import get_skill_config
from app.schemas import SessionType

log = logging.getLogger(__name__)


def _migrate_legacy_req_dir(legacy: Path, target: Path) -> None:
    """把旧版 uuid 命名目录中的文件整体迁入 derive 命名目录（同步调用）。"""
    target.mkdir(parents=True, exist_ok=True)
    for p in list(legacy.iterdir()):
        if p.is_file():
            shutil.move(str(p), str(target / p.name))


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


async def _push_mirror(slot: Any, tar_bytes: bytes) -> bool:
    """把需求文档全量镜像（tar.gz，源文件 + .md）推送到会话容器。

    容器侧先清空目录再解压（``extract_all_tar``），因此推送成功后容器副本
    与 backend 权威目录完全一致。失败返回 False 由调用方决定是否提示，
    不抛异常（上传/对话轮次不因同步失败而报错）。
    """
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.post(
                f"{slot.control_url}/requirement-docs/sync",
                data=tar_bytes,
                headers={"Content-Type": "application/gzip"},
                timeout=aiohttp.ClientTimeout(total=60),
            ) as resp:
                if resp.status != 200:
                    log.warning("镜像需求文档到容器失败：HTTP %s", resp.status)
                    return False
                return True
    except Exception as exc:
        log.warning("镜像需求文档到容器异常（忽略）：%s", exc)
        return False


async def _self_heal_from_minio(live: Any, module: str, req_dir: Path) -> bool:
    """backend 权威目录缺失/为空时，从 MinIO 会话存档拉回需求文档。

    放弃宿主机挂载后，backend 容器重建会丢失 /workspaces 可写层；会话存档
    里的 requirement-docs.tar.gz 是需求文档唯一持久化副本，此处作为自愈
    入口（仅当目录不存在或为空时触发，避免覆盖既有内容）。
    """
    login = getattr(live, "login_name", None) or getattr(live, "tenant_id", None)
    # 容器侧会话隔离状态一律以 derive session_id 命名（工作区目录 / MinIO
    # 存档 key 均如此，见 app.pool.agent._start_oh / _save_to_minio），
    # 自愈拉回的存档 key 必须同源，uuid 路由 id 读不到存档。
    sid = getattr(live, "session_id", None) or str(getattr(live, "sid", ""))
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


async def reconcile_requirement_docs(live: Any, *, allow_empty: bool = False) -> bool:
    """把需求文档与对应会话容器对齐（仅预暖池会话；失败容错）。

    流程：
      0. 自愈：backend 权威目录缺失/为空时先从 MinIO 拉回需求文档；
      1. pull：容器内 Agent 生成的 .md 解析产物 → backend 权威目录
         （只接受仍有同名源文件、且非用户上传的条目；已淘汰文档的孤儿
         .md 丢弃，避免反向污染 backend）；
      2. push：backend 权威目录整体镜像 → 容器（先清空再解压，源文件、
         解析产物 .md 与上传清单一起覆盖），容器副本与 backend 完全一致。

    一致性由「整目录替换」保证，不依赖容器侧的淘汰规则：容器不会残留
    上一份快照里的多余文件或孤儿 .md，也不需要自己判断哪个文件「最新」。

    ``allow_empty``：backend 目录里一个源文件都没有时是否仍推送空镜像。
    默认 False（上传/提交路径），因为此时可能是 backend 权威目录刚丢数据，
    推空会把容器里唯一一份 .md 也清掉；删除接口显式传 True —— 用户主动
    删光所有文件时容器必须跟着清空。

    返回是否同步成功：False 表示容器仍是旧快照（未激活 / 会话不匹配 /
    网络或控制端口失败 / backend 目录为空且不允许清空），调用方（上传
    接口）据此提示用户「待下一轮对话前重试」，而不是假装已生效。任一步
    失败都不抛异常，不阻塞上传与对话轮次。
    """
    warm_idx = getattr(live, "warm_pool_index", None)
    if warm_idx is None:
        return True  # 本地进程模式：同机共享文件系统，无需同步
    try:
        from app.pool.manager import PoolSlotState, get_warm_pool

        warm = await get_warm_pool()
        slot = warm.get_slot(warm_idx)
        # 会话匹配以 derive session_id 为准：槽位 session_id 是 activate 时
        # 写入的 derive id（live.session_id），与 uuid 路由 id（live.sid）
        # 不同名，用后者比较恒不匹配导致同步被静默跳过（上传文件到不了池）。
        live_sid = getattr(live, "session_id", None) or str(getattr(live, "sid", ""))
        if (
            slot is None
            or slot.state != PoolSlotState.ACTIVE
            or slot.session_id != live_sid
        ):
            log.warning(
                "需求文档同步跳过：槽位 %s 状态 %s（需 ACTIVE 且会话匹配）",
                warm_idx, getattr(slot, "state", None),
            )
            return False
        module = _module_of(live)
        # 预暖池容器内工作区/需求文档目录以 derive session_id 命名，backend
        # 权威目录必须同源，否则 push 落点与注入给 Agent 的绝对路径都对不上。
        req_dir = requirement_dir(Path(live.cwd), session_id=live_sid)
        if not req_dir.is_dir() or not any(req_dir.iterdir()):
            # allow_empty（删除接口显式清空）时不得迁移/自愈：MinIO 存档与旧
            # 版目录里都还是删除前的旧副本，拉回来会把用户刚删的文件复活。
            if not allow_empty:
                # 旧版 backend 权威目录以 uuid 路由 id 命名（requirement-docs/{
                # 路由 sid}），与容器侧 derive 命名不一致；发现旧目录有内容时整体
                # 迁入 derive 目录，避免已上传文件丢失（仅当新目录为空时迁一次）。
                legacy = requirement_dir(Path(live.cwd))
                if legacy != req_dir and legacy.is_dir() and any(legacy.iterdir()):
                    try:
                        await asyncio.to_thread(_migrate_legacy_req_dir, legacy, req_dir)
                        log.info(
                            "需求文档旧目录迁移完成：%s → %s", legacy, req_dir,
                        )
                    except Exception as exc:
                        log.warning("需求文档旧目录迁移失败（忽略）: %s", exc)
                # 自愈：backend 权威目录为空（容器重建 / 新 backend），先从 MinIO
                # 拉回需求文档；拉回失败则说明该会话确实没有需求文档（不提前
                # 返回——pull 仍会把容器内 Agent 已解析的 .md 回传，避免重复解析）。
                await _self_heal_from_minio(live, module, req_dir)
        # 1) pull：容器 .md → backend（只收仍有同名源文件的解析产物，
        #    已淘汰文档的孤儿 .md 不会回流）
        md_tar = await _pull_md_tar(slot)
        if md_tar is not None:
            await asyncio.to_thread(replace_md_from_tar, req_dir, md_tar)
        else:
            # pull 失败仍继续镜像（用户刚上传的源文件必须送达容器，优先级
            # 高于解析缓存）；代价是容器内镜像后被清掉的 .md 需重新解析，
            # 下一轮对话会重建，不影响源文件。
            log.info("拉取解析产物失败，本次镜像不含容器内最新 .md：%s", req_dir)
        # 2) push：backend 全量镜像 → 容器（先清空再解压，源文件、.md 与
        #    上传清单同时对齐）。目录里一个源文件都没有时不推送：空包会清空
        #    容器副本（可能持有唯一一份 .md），保守跳过等有内容时再收敛。
        #    源文件判定与计数口径同源（source_files：非 .md + 清单内 .md），
        #    避免「只上传了 .md 文档」被误判为空目录而永远不同步。
        has_source = bool(source_files(req_dir))
        if not has_source and not allow_empty:
            log.info("需求文档目录无源文件，跳过镜像：%s", req_dir)
            return False
        mirror_tar = await asyncio.to_thread(collect_all_tar, req_dir)
        return await _push_mirror(slot, mirror_tar)
    except Exception as exc:
        log.warning("需求文档同步失败（忽略，回退原逻辑）：%s", exc)
        return False
