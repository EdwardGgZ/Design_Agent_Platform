"""技能分发（backend 侧）：把所需技能注入目标容器的技能目录。

唯一技能注入机制：目标容器（预暖池容器 / 一次性会话容器）不挂载
/skills 全量源，由 backend 从自身 /skills（compose 已挂载，ro）读取
所需技能目录，tar 打包后经 aiodocker put_archive 注入 —— 容器内严格
只有当前会话所需技能。

注入目标为 oh 实际加载点（镜像已烘焙空目录）。
"""

from __future__ import annotations

import io
import logging
import os
import tarfile
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# 容器内技能目录：oh 实际加载点（镜像已烘焙空目录），允许在容器
# "已创建未启动"时直接 put_archive（此时无法 exec mkdir/清空）。
SKILL_PRIMARY_DIR = "/root/.openharness/skills"

# 一次性 exec：确保目标目录存在并清空旧技能（-f 容忍空 glob）
_CLEANUP_CMD = (
    "mkdir -p /root/.openharness/skills && "
    "rm -rf /root/.openharness/skills/*"
)


def _skill_source_root() -> Path:
    """backend 侧技能源根（compose 挂载 /skills，ro，可被 SKILLS_ROOT 覆盖）。"""
    return Path(os.getenv("SKILLS_ROOT", "/skills"))


def build_skill_tarball(skill_names: list[str]) -> tuple[bytes, list[str]]:
    """把所需技能目录打包为 tar 字节流；返回 (tar_bytes, 实际打包的技能名)。

    bundle 目录（无顶层 SKILL.md 的技能集合，如 skills/hyperframes/）会展开：
    其一级子项各自作为技能根下的顶层条目打包。oh 的 skill 工具只扫描
    <root>/<skill>/SKILL.md 一层目录，展开后 bundle 内的每个技能（含入口
    hyperframes/ 及其 references/）都能被注册，同时保留 bundle 内部的
    ../ 相对引用关系。
    """
    source = _skill_source_root()
    packed: list[str] = []
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name in skill_names:
            src = source / name
            if not src.is_dir():
                logger.warning("技能源缺失：%s（跳过）", src)
                continue
            if (src / "SKILL.md").is_file():
                # 标准技能：整个目录即一个技能
                tf.add(src, arcname=name)
                packed.append(name)
                continue
            # 技能 bundle：展开一级子项（目录/文件各自作为顶层条目）
            children = sorted(src.iterdir())
            for child in children:
                tf.add(child, arcname=child.name)
            packed.append(name)
            logger.info(
                "技能 bundle 展开：%s → %s",
                name, ", ".join(c.name for c in children),
            )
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
    docker: Optional[Any],
    container_name: str,
    skill_names: list[str],
    *,
    clean: bool = True,
    targets: Optional[list[str]] = None,
) -> None:
    """注入所需技能到容器技能目录（oh 加载点 SKILL_PRIMARY_DIR）。

    clean=True（默认）：先 exec 清空技能目录再注入——适用于运行中的容器
    （预暖池激活 / 会话结束清理）。
    clean=False：跳过清空直接 put_archive——适用于"已创建未启动"的容器
    （exec 尚不可用；镜像已烘焙空目录，天然无残留），通常在
    container.start() 之前调用，保证 oh 启动扫描技能时目录已就绪。
    targets：覆盖注入目录（默认仅 SKILL_PRIMARY_DIR）。
    """
    if docker is None:
        logger.warning("技能分发：docker 客户端不可用，跳过")
        return
    if clean:
        await _clear_skills(docker, container_name)
    if not skill_names:
        return
    data, packed = build_skill_tarball(skill_names)
    if not packed:
        return
    for target in (targets if targets is not None else [SKILL_PRIMARY_DIR]):
        try:
            container = await docker.containers.get(container_name)
            await container.put_archive(target, data)
        except Exception as exc:
            logger.warning("技能分发：注入 %s:%s 失败：%s", container_name, target, exc)
