"""需求文档上传支持：源文件保存与对话注入提示。

上传的需求说明文档（pdf / docx / pptx / html）保存在**会话工作区之外**的
module 级目录 ``requirement-docs/{sid}/`` 下（路径 ``{workspace_root}/{module}/
requirement-docs/{sid}/``），与 Agent 的项目产物目录（``{module}/{sid}/``）
完全隔离，避免 Agent 清空工作区重新设计时误删用户原始资料。

Agent 访问方式：不建软链接，轮次提交时平台把「源文件**绝对路径** + 解析提示」
注入用户消息，由模型自行读取；解析产物（.md）也写到该目录（与源文件同目录、
同名）。backend 持有权威副本（宿主机 ``./data/workspaces`` 持久化）；池容器内
保存本会话的**运行时私有副本**（仅对应会话容器可见，容器不共享工作区卷）。
轮次提交时经容器控制端口双向同步：源文件（非 .md）backend → 容器、解析产物
（.md）容器 → backend；本地进程模式（非预暖池）同机共享文件系统，无需同步。

解析由智能体（模型）在池容器内完成：每个池容器恒携带 read-document 技能，
系统提示词提示模型——如用户消息标注了需求文档路径，调用该技能把源文件
解析为 markdown，产物输出到与源文件同目录、同名 .md。

后端不直接运行解析脚本；若某文档已在先前轮次解析出同名 .md，则直接把
解析内容注入，避免模型重复解析。
"""

from __future__ import annotations

import io
import logging
import shutil
import tarfile
from pathlib import Path

log = logging.getLogger(__name__)

# 支持的文档扩展名（read-document 技能可解析的类型；txt/html/md 为纯文本可直接读取）
SUPPORTED_DOC_EXTS = (".pdf", ".docx", ".pptx", ".html", ".md", ".txt")

# 图片扩展名（多模态模型额外放行）
SUPPORTED_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif")


def is_supported_image(filename: str) -> bool:
    return Path(filename).suffix.lower() in SUPPORTED_IMAGE_EXTS

# 需求文档目录名（纯 ASCII，避免路径中文问题）。真实目录位于工作区外的
# module 级：{workspace_root}/{module}/{REQ_DIR_NAME}/{sid}/
REQ_DIR_NAME = "requirement-docs"

# 单个上传文件大小上限（10MB，解析后文本一般远小于源文件）
# 与前端「上传文档」悬停须知的第一行同源（DocChips.UPLOAD_TIP_LINES），改动需两侧同步。
MAX_UPLOAD_SIZE = 10 * 1024 * 1024

# 保留需求文档目录的提示（注入给 Agent 的固定约束）
_KEEP_REQ_DIR_NOTE = (
    f"注意：「{REQ_DIR_NAME}/」目录中的上传文件是用户的原始资料，"
    "它们保存在会话工作区之外的独立用户资料目录中"
    f"（module 级「{REQ_DIR_NAME}/」目录下），清空工作区重新设计不会影响该目录；"
    "任何时候都不得删除该目录及其中的任何文件。"
)


def is_supported(filename: str) -> bool:
    return Path(filename).suffix.lower() in SUPPORTED_DOC_EXTS


def requirement_dir(cwd: Path, session_id: str | None = None) -> Path:
    """需求文档真实存储目录（工作区外，module 级）。

    cwd 为会话工作区 ``{workspace_root}/{module}/{sid}``；默认返回
    ``{workspace_root}/{module}/requirement-docs/{cwd.name}``。预暖池容器内
    工作区与 backend 的 uuid 路由 cwd 不同名（容器用 derive session_id，见
    app.pool.agent._start_oh），传入 ``session_id`` 时以它作为目录名，保证
    backend 权威目录与容器私有副本路径一致（注入给 Agent 的绝对路径在容器
    内可命中）。
    """
    cwd = Path(cwd)
    name = session_id or cwd.name
    return cwd.parent / REQ_DIR_NAME / name


# ── tar 同步工具（backend 权威目录 ↔ 会话容器私有副本） ──────────────────
# 源文件（pdf/docx/pptx/html，非 .md）以 backend 为准，提交时全量推送到会话
# 容器；解析产物（.md）以容器为准（Agent 在容器内生成），提交时拉回 backend
# 供 build_requirement_context 注入，避免重复解析。tar 条目一律用扁平文件名
#（仅 basename），从源头杜绝路径穿越。均为同步文件操作，调用方（backend 异步
# 上下文 / 容器 async 端点）应用 asyncio.to_thread 包装。


def collect_sources_tar(req_dir: Path) -> bytes:
    """打包目录内全部源文件（非 .md）为 tar.gz 字节流（条目为扁平文件名）。"""
    req_dir = Path(req_dir)
    buf = io.BytesIO()
    if req_dir.is_dir():
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for p in sorted(req_dir.iterdir()):
                if p.is_file() and p.suffix.lower() != ".md":
                    tf.add(p, arcname=p.name)
    return buf.getvalue()


def collect_md_tar(req_dir: Path) -> bytes:
    """打包目录内全部 .md 解析产物为 tar.gz 字节流（条目为扁平文件名）。"""
    req_dir = Path(req_dir)
    buf = io.BytesIO()
    if req_dir.is_dir():
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for p in sorted(req_dir.iterdir()):
                if p.is_file() and p.suffix.lower() == ".md":
                    tf.add(p, arcname=p.name)
    return buf.getvalue()


def _extract_flat(tf: tarfile.TarFile, member: tarfile.TarInfo, out_dir: Path) -> None:
    """把 tar 成员解压为 out_dir 下的扁平文件（忽略非文件成员，防路径穿越）。"""
    name = Path(member.name).name
    if not name:
        return
    src = tf.extractfile(member)
    if src is None:
        return
    out = out_dir / name
    with src, out.open("wb") as dst:
        shutil.copyfileobj(src, dst)


def safe_extractall(tar: tarfile.TarFile, dest: Path) -> None:
    """安全解压：拒绝路径穿越 / 绝对路径 / 链接与设备成员（Zip-Slip 防护）。

    官方 ``filter="data"``（Python ≥3.11.4 可用，3.12 起为默认语义）会拒绝
    绝对路径、``..`` 越界以及链接/设备成员；旧版本无该参数时回退为逐成员
    校验再解压。存档内容可控（Agent 生成的文件名、可被注入的 MinIO 存档），
    直接 ``tar.extractall(path=...)`` 可写到解压目标之外，故 tar 解压一律
    走本函数。
    """
    dest = Path(dest)
    try:
        tar.extractall(path=str(dest), filter="data")
        return
    except TypeError:
        # 旧 Python：无 filter 参数，走下方逐成员校验
        pass
    root = dest.resolve()
    for m in tar.getmembers():
        if m.issym() or m.islnk() or m.isdev():
            raise ValueError(f"存档成员含链接/设备，拒绝解压: {m.name}")
        target = (dest / m.name.lstrip("/")).resolve()
        if target != root and root not in target.parents:
            raise ValueError(f"存档成员越界（Zip-Slip）: {m.name}")
    tar.extractall(path=str(dest))


def replace_sources_from_tar(req_dir: Path, tar_bytes: bytes) -> None:
    """删除目录内全部源文件（非 .md）后解压 tar 覆盖（保留 .md 不动）。"""
    req_dir = Path(req_dir)
    req_dir.mkdir(parents=True, exist_ok=True)
    for p in list(req_dir.iterdir()):
        if p.is_file() and p.suffix.lower() != ".md":
            p.unlink()
    if not tar_bytes:
        return
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
        for member in tf.getmembers():
            _extract_flat(tf, member, req_dir)


def replace_md_from_tar(req_dir: Path, tar_bytes: bytes) -> None:
    """用容器回传的 .md 归档覆盖目录内已有的 .md（源文件不动）。

    注意：容器侧无 .md 时 ``collect_md_tar`` 仍返回**空的 tar.gz**（gzip
    header/trailer 使字节串非空），所以「tar_bytes 非空」不等于「有内容」。
    必须先确认归档含文件成员再删除：先删后解会把 backend 已缓存的解析产物
    清空，用户上传文档的解析结果被静默丢弃，Agent 下一轮还得重新解析
    （也抵消 ``_self_heal_from_minio`` 刚拉回的 .md）。无成员时视为
    「无更新」，直接返回不做任何删除。
    """
    req_dir = Path(req_dir)
    req_dir.mkdir(parents=True, exist_ok=True)
    if not tar_bytes:
        return
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
        members = [m for m in tf.getmembers() if m.isfile()]
        if not members:
            return
        for p in list(req_dir.iterdir()):
            if p.is_file() and p.suffix.lower() == ".md":
                p.unlink()
        for member in members:
            _extract_flat(tf, member, req_dir)


def collect_all_tar(req_dir: Path) -> bytes:
    """打包目录内**全部**文件（源文件 + .md 解析产物）为 tar.gz。

    用于 MinIO 会话存档的 requirement-docs.tar.gz（backend 权威目录 ↔ 容器
    私有副本均可打包，恢复时全量解压回目标目录）。目录不存在或为空时返回
    空字节流。
    """
    req_dir = Path(req_dir)
    buf = io.BytesIO()
    if req_dir.is_dir():
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for p in sorted(req_dir.iterdir()):
                if p.is_file():
                    tf.add(p, arcname=p.name)
    return buf.getvalue()


def extract_all_tar(req_dir: Path, tar_bytes: bytes) -> None:
    """清空目录后全量解压 tar（源文件 + .md 一起覆盖）。"""
    req_dir = Path(req_dir)
    req_dir.mkdir(parents=True, exist_ok=True)
    for p in list(req_dir.iterdir()):
        if p.is_file():
            p.unlink()
    if not tar_bytes:
        return
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
        for member in tf.getmembers():
            _extract_flat(tf, member, req_dir)


def build_requirement_context(cwd: Path, filenames: list[str], session_id: str | None = None) -> str:
    """把上传需求文档的注入文本拼接为引导 Agent 的说明。

    cwd 为会话工作区；filenames 为 ``requirement-docs/`` 目录下的源文件名列表。
    session_id 为预暖池会话的 derive 快照 id（容器内工作区/需求文档目录名），
    本地进程模式传 None（同机共享文件系统，目录名取 cwd.name）。
    - html / txt：纯文本，提示 Agent 直接用 read_file 读取源文件内容；
    - 同名 .md 已存在（先前轮次 Agent 已通过 read-document 技能解析）
      → 直接附上解析内容，模型不必重复解析；
    - 同名 .md 不存在（本轮首次携带该文档）→ 给出源文件绝对路径并提示
      调用 read-document 技能解析，产物输出到与源文件同目录、同名 .md。
    不存在的源文件静默跳过（用户可能在会话工作区中手动删除）。
    """
    req_dir = requirement_dir(cwd, session_id)
    blocks: list[str] = []
    for name in filenames:
        safe_name = Path(name).name
        src = req_dir / safe_name
        if not src.exists():
            continue
        is_plain_text = src.suffix.lower() in (".html", ".txt")
        if is_plain_text:
            # HTML / TXT 是纯文本，Agent 直接用 read_file 读取即可，无需转换
            blocks.append(
                f"【需求说明文档】用户上传了需求文档：{src}\n"
                + "该文档为纯文本，无需转换，请直接用 read_file 读取该文件，"
                + "以其内容作为本次需求依据进行设计。\n"
                + _KEEP_REQ_DIR_NOTE
            )
            continue
        md = req_dir / (src.stem + ".md")
        if md.exists():
            try:
                content = md.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            blocks.append(
                f"【需求说明文档】文件：{safe_name}\n"
                + f"（以下内容为先前轮次由 read-document 技能解析所得；"
                + f"如需查看原文件/原文排版，请读取 {src}）\n\n{content}"
            )
        else:
            blocks.append(
                f"【需求说明文档】用户上传了需求文档：{src}\n"
                + "该文档尚未解析为文本，请先调用 read-document 技能解析它：\n"
                + f"1. 以源文件 {src} 作为技能输入；\n"
                + f"2. 解析产物输出到与源文件同目录、同名 .md（即 {md}）；\n"
                + "3. 读取解析出的 markdown，以其内容作为本次需求依据进行设计。\n"
                + _KEEP_REQ_DIR_NOTE
            )
    return "\n\n".join(blocks)
