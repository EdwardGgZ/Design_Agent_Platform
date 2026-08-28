"""技能分发（backend 侧）：把所需技能注入目标容器的技能目录。

替代旧机制（宿主机 /skills 全量挂载进容器 + 容器内 cp）：目标容器
（预暖池容器 / 一次性会话容器）不再挂载 /skills 全量源，由 backend
从自身 /skills（compose 已挂载，ro）读取所需技能目录，tar 打包后经
aiodocker put_archive 注入 —— 容器内严格只有当前会话所需技能。

目标目录与 oh-wrapper.sh 保持一致（oh 实际加载点 + 历史冗余目标）。
"""

from __future__ import annotations

import io
import logging
import os
import tarfile
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# 容器内技能目录（与 oh-wrapper.sh sync_skills_to 一致）
SKILL_TARGET_DIRS = ("/root/.openharness/skills", "/app/skills", "/workspaces/skills")

# 一次性 exec：确保目标目录存在并清空旧技能（-f 容忍空 glob）
_CLEANUP_CMD = (
    "mkdir -p /root/.openharness/skills /app/skills /workspaces/skills && "
    "rm -rf /root/.openharness/skills/* /app/skills/* /workspaces/skills/*"
)


def _skill_source_root() -> Path:
    """backend 侧技能源根（compose 挂载 /skills，ro，可被 SKILLS_ROOT 覆盖）。"""
    return Path(os.getenv("SKILLS_ROOT", "/skills"))


def build_skill_tarball(skill_names: list[str]) -> tuple[bytes, list[str]]:
    """把所需技能目录打包为 tar 字节流；返回 (tar_bytes, 实际打包的技能名)。"""
    source = _skill_source_root()
    packed: list[str] = []
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name in skill_names:
            src = source / name
            if not src.is_dir():
                logger.warning("技能源缺失：%s（跳过）", src)
                continue
            tf.add(src, arcname=name)
            packed.append(name)
    return buf.getvalue(), packed


async def _clear_skills(docker: Any, container_name: str) -> None:
    """清空目标容器技能目录（会话结束 / 激活前调用，保证无残留）。"""
    try:
        container = await docker.containers.get(container_name)
        exec_inst = await container.exec(
            cmd=["sh", "-c", _CLEANUP_CMD], stdout=False, stderr=False,
        )
        # aiodocker 0.27：start() 为同步方法（返回 Stream，不可 await）；
        # read_out() 读到 None 即命令执行完毕，确保后续 put_archive 时目录已建好。
        stream = exec_inst.start()
        while await stream.read_out() is not None:
            pass
    except Exception as exc:
        logger.warning("技能清理：容器 %s 清空失败：%s", container_name, exc)


async def clear_skills(docker: Optional[Any], container_name: str) -> None:
    """对外清空入口（docker 客户端不可用时静默跳过）。"""
    if docker is None:
        return
    await _clear_skills(docker, container_name)


async def put_skills(
    docker: Optional[Any], container_name: str, skill_names: list[str]
) -> None:
    """清空目标容器技能目录后注入所需技能（无技能时仅清空）。"""
    if docker is None:
        logger.warning("技能分发：docker 客户端不可用，跳过")
        return
    await _clear_skills(docker, container_name)
    if not skill_names:
        return
    data, packed = build_skill_tarball(skill_names)
    if not packed:
        return
    for target in SKILL_TARGET_DIRS:
        try:
            container = await docker.containers.get(container_name)
            await container.put_archive(target, data)
        except Exception as exc:
            logger.warning("技能分发：注入 %s:%s 失败：%s", container_name, target, exc)
