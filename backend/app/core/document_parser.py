"""需求文档上传支持：源文件保存与对话注入提示。

上传的需求说明文档（pdf / docx / pptx / html）保存在**会话工作区之外**的
module 级目录 ``requirement-docs/{sid}/`` 下（路径 ``{workspace_root}/{module}/
requirement-docs/{sid}/``），与 Agent 的项目产物目录（``{module}/{sid}/``）
完全隔离，避免 Agent 清空工作区重新设计时误删用户原始资料。

Agent 访问方式：不建软链接，轮次提交时平台把「源文件**绝对路径** + 解析提示」
注入用户消息，由模型自行读取；解析产物（.md）也写到该目录（与源文件同目录、
同名）。backend 持有权威副本（宿主机 ``./data/workspaces`` 持久化）；池容器内
保存本会话的**运行时私有副本**（仅对应会话容器可见，容器不共享工作区卷）。
同步经容器控制端口双向进行：

- backend → 容器：**整目录镜像**（源文件 + 解析产物 .md + 上传清单），容器先
  清空再解压，因此副本与 backend 完全一致，不存在容器侧残留文件；
- 容器 → backend：只回传解析产物 .md，且只接受仍有同名源文件的条目。

用户上传的 `.md` 与 Agent 解析产出的 `.md` 扩展名相同，用 ``_uploaded.json``
清单显式区分：清单内的 `.md` 是源文件（计入数量上限），其余 `.md` 才是解析
产物（不计数）。清单随镜像与 MinIO 存档一起持久化。

本地进程模式（非预暖池）backend 与 oh 子进程同机共享文件系统，无需同步。

解析由智能体（模型）在池容器内完成：每个池容器恒携带 read-document 技能，
系统提示词提示模型——如用户消息标注了需求文档路径，调用该技能把源文件
解析为 markdown，产物输出到与源文件同目录、同名 .md。

后端不直接运行解析脚本；若某文档已在先前轮次解析出同名 .md，则直接把
解析内容注入，避免模型重复解析。
"""

from __future__ import annotations

import io
import json
import logging
import os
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

# 用户上传清单文件名（记录「哪些文件名是用户主动上传的源文件」）。
# .md 既是合法上传类型又是解析产物格式，仅靠扩展名/同名源文件无法在
# 「源文件被淘汰后」区分「用户上传的 .md」与「孤儿产物 .md」，故引入
# 显式清单。该文件随 collect_all_tar 一起打包进 MinIO 会话存档持久化。
UPLOADED_MANIFEST = "_uploaded.json"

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


def _is_manifest(p: Path) -> bool:
    """清单文件本身不是源文件 / 解析产物，所有遍历须跳过。"""
    return p.name == UPLOADED_MANIFEST


def read_uploaded_manifest(req_dir: Path) -> set[str]:
    """读取用户上传清单，返回已上传文件名集合（清单缺失/损坏返回空集）。"""
    manifest = req_dir / UPLOADED_MANIFEST
    try:
        if not manifest.is_file():
            return set()
        data = json.loads(manifest.read_text(encoding="utf-8"))
        names = data.get("filenames", []) if isinstance(data, dict) else []
        return {str(n) for n in names}
    except (OSError, ValueError):
        return set()


def write_uploaded_manifest(req_dir: Path, filenames: set[str]) -> None:
    """写入用户上传清单（原子写：先写临时文件再替换，避免损坏）。"""
    req_dir.mkdir(parents=True, exist_ok=True)
    manifest = req_dir / UPLOADED_MANIFEST
    tmp = req_dir / (UPLOADED_MANIFEST + ".tmp")
    tmp.write_text(
        json.dumps({"filenames": sorted(filenames)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    tmp.replace(manifest)


def is_uploaded_doc(req_dir: Path, p: Path) -> bool:
    """判断文件是否为「用户主动上传的源文件」（含上传的 .md）。

    判据：文件名在用户上传清单（_uploaded.json）里。清单是上传/删除/淘汰时
    同步维护的显式记录，不依赖文件名推断，源文件被淘汰后仍能可靠区分
    「用户上传的 .md」与「孤儿产物 .md」。
    """
    if _is_manifest(p):
        return False
    return p.name in read_uploaded_manifest(req_dir)


def _has_sibling_source(req_dir: Path, stem: str) -> bool:
    """判断某 stem 在目录里是否存在同名的非 .md 源文件（含图片）。"""
    return any(
        (req_dir / (stem + ext)).is_file()
        for ext in SUPPORTED_DOC_EXTS + SUPPORTED_IMAGE_EXTS
        if ext != ".md"
    )


def is_parsed_md(req_dir: Path, p: Path) -> bool:
    """判断一个 .md 文件是否为「Agent 解析产物」（有同名源文件、非用户上传）。"""
    if p.suffix.lower() != ".md" or _is_manifest(p):
        return False
    if is_uploaded_doc(req_dir, p):
        return False
    return _has_sibling_source(req_dir, p.stem)


def is_orphan_md(req_dir: Path, p: Path) -> bool:
    """判断一个 .md 文件是否为「孤儿产物」（源文件已被淘汰、非用户上传）。

    孤儿 .md = .md 且不在用户上传清单、且目录里无同名非 .md 源文件。它是
    backend 淘汰源文件后残留的旧解析产物（正常同步已在源头清理，仅自愈恢复
    历史快照时可能带回），应清理、不计入 total；上传流程会在淘汰前把它
    删掉，因此不会随着整目录镜像扩散到容器。
    """
    if p.suffix.lower() != ".md" or _is_manifest(p):
        return False
    if is_uploaded_doc(req_dir, p):
        return False
    return not _has_sibling_source(req_dir, p.stem)


def source_files(req_dir: Path) -> list[Path]:
    """返回目录内「用户上传的源文件」列表，用于上限计数与淘汰。

    源文件 = 非 .md 文件（含图片、txt）+ 清单里记录的 .md 源文档。
    Agent 解析产物 .md、孤儿 .md、清单文件本身都不计入 —— 它们不是用户
    上传的文件，占用配额会导致「传了 5 个文档后传图片被挤掉」这类误判。
    """
    req_dir = Path(req_dir)
    if not req_dir.is_dir():
        return []
    uploaded = read_uploaded_manifest(req_dir)
    out: list[Path] = []
    for p in req_dir.iterdir():
        if not p.is_file() or _is_manifest(p):
            continue
        if p.suffix.lower() == ".md":
            if p.name in uploaded:
                out.append(p)
            continue
        out.append(p)
    return out


def requirement_dir(cwd: Path, session_id: str | None = None) -> Path:
    """需求文档存储目录（工作区外，module 级）；目录名默认取 cwd 名。

    业务代码请用 ``session_requirement_dir`` / ``adopt_legacy_req_dir``，
    本函数只负责「给定目录名拼路径」这一件事。
    """
    cwd = Path(cwd)
    name = session_id or cwd.name
    return cwd.parent / REQ_DIR_NAME / name


def session_requirement_dir(cwd: Path) -> Path:
    """会话需求文档权威目录：目录名恒为 derive 快照 id。

    目录名只由工作区**绝对路径**决定，与会话此刻是否占用预暖容器槽位无关。
    这一点是硬约束：上传、删除、提交注入、容器镜像、MinIO 存档五条链路必须
    落在同一目录，否则同一会话的文件会分裂成两份（用户侧表现为「切 pool 后
    刚传的文件不见了」）。derive 命名同时保证与容器内私有副本同名 —— 容器
    侧目录也是 derive id（见 app.pool.agent 的 activate / requirement-docs
    接口），注入给 Agent 的绝对路径在容器内才能命中。
    """
    from app.runtime.factory import derive_session_id

    cwd = Path(cwd)
    return requirement_dir(cwd, session_id=derive_session_id(cwd))


def adopt_legacy_req_dir(cwd: Path, target: Path | None = None) -> Path:
    """返回会话需求文档目录，并把历史 uuid 命名目录里的文件迁入（同步）。

    旧版按 uuid 路由 id 命名目录（``requirement-docs/{uuid}``），与容器侧的
    derive 命名不一致：遗留文件既不会被镜像进容器，也不会被打包进 MinIO
    存档，等于凭空消失。这里把旧目录里的文件搬到目标目录，重复调用无副作用。

    搬迁以**文件**为单位（不是「目录为空才整体搬」）：目标目录已有新上传的
    文件时，历史遗留文件照样能补进来；同名文件以目标目录版本为准、旧的不覆盖；
    中途失败或并发下已搬过的文件下次自动跳过，不会出现「搬了一半就永久不搬」。

    ``target`` 缺省按工作区现算 derive 目录；调用方持有平台侧的 derive id
    时直接传入，保证与容器副本目录逐字一致。
    """
    cwd = Path(cwd)
    target = target or session_requirement_dir(cwd)
    legacy = requirement_dir(cwd)
    if legacy == target or not legacy.is_dir():
        return target
    target.mkdir(parents=True, exist_ok=True)
    # 清单先合并：_uploaded.json 是「用户上传的 .md 也是源文件」的唯一依据，
    # 两个目录各有一份时不能按同名跳过（丢了旧清单，搬过去的 .md 会被当成
    # Agent 解析产物，不计数量、还可能被当孤儿 .md 丢掉）。
    legacy_manifest = legacy / UPLOADED_MANIFEST
    if legacy_manifest.is_file():
        write_uploaded_manifest(
            target, read_uploaded_manifest(target) | read_uploaded_manifest(legacy)
        )
        legacy_manifest.unlink(missing_ok=True)
    moved = 0
    for p in list(legacy.iterdir()):
        if not p.is_file() or _is_manifest(p):
            continue
        dest = target / p.name
        if dest.exists():
            # 目标已有同名文件（更新的一份）：保留目标，旧副本原地留着待人工确认，
            # 不能覆盖用户的当前数据。
            continue
        try:
            shutil.move(str(p), str(dest))
            moved += 1
        except OSError as exc:
            log.warning("需求文档旧目录迁移失败（下次访问重试）: %s → %s（%s）", p, dest, exc)
    if moved:
        log.info("需求文档旧目录迁移完成：%s → %s（%d 个文件）", legacy, target, moved)
    return target


# ── tar 同步工具（backend 权威目录 ↔ 会话容器私有副本） ──────────────────
# backend 目录是唯一事实源：上传时就淘汰到上限（源文件 ≤ MAX_REQ_DOCS），
# 同步时把「源文件 + .md」整体镜像到会话容器（先清空目录再解压），因此
# 容器内文件数量与 .md 集合天然与 backend 一致，不依赖 mtime 或容器侧规则。
# 反向只拉回 .md 解析产物（Agent 在容器内生成），且只接受仍有同名源文件的
# 条目，避免已淘汰文档的解析产物回流。tar 条目一律用扁平文件名
#（仅 basename），从源头杜绝路径穿越。均为同步文件操作，调用方（backend 异步
# 上下文 / 容器 async 端点）应用 asyncio.to_thread 包装。


def collect_md_tar(req_dir: Path) -> bytes:
    """打包目录内全部 .md 解析产物为 tar.gz 字节流（条目为扁平文件名）。

    只打包「解析产物 .md」（有同名非 .md 源文件，且非用户上传）。用户上传的
    .md（清单记录）与孤儿 .md 不在此打包——前者走源文件 push 通道，后者应
    清理。判据见 is_parsed_md。
    """
    req_dir = Path(req_dir)
    buf = io.BytesIO()
    if req_dir.is_dir():
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for p in sorted(req_dir.iterdir()):
                if p.is_file() and is_parsed_md(req_dir, p):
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
    # 保留归档内 mtime：需求文档的「最近上传」淘汰顺序依赖文件时间
    # （routers.sessions._evict_oldest_docs 按 st_mtime 排序）。解压重写会把
    # 所有文件时间改成当前时刻 —— MinIO 自愈 / 容器镜像之后顺序退化为目录
    # 顺序，淘汰会删错文件（留下旧的、删掉刚上传的）。
    try:
        os.utime(out, (member.mtime, member.mtime))
    except OSError:
        pass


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


def replace_md_from_tar(req_dir: Path, tar_bytes: bytes) -> list[str]:
    """把容器回传的 .md 解析产物并入目录，返回实际写入的文件名列表。

    只接受**仍有同名源文件**的条目：源文件集合在 backend 侧已是权威（上传
    时即淘汰到上限），容器里源文件已被淘汰的 .md 属于孤儿解析产物，若回传
    会让 backend 目录长期膨胀，并在下一轮全量镜像时又推回容器，表现为
    「容器里文件越积越多」。孤儿条目直接丢弃。

    只接受**仍有同名源文件**的条目：源文件集合在 backend 侧已是权威（上传
    时即淘汰到上限），容器里源文件已被淘汰的 .md 属于孤儿解析产物，若回传
    会让 backend 目录长期膨胀，并在下一轮全量镜像时又推回容器，表现为
    「容器里文件越积越多」。孤儿条目直接丢弃。

    不再「先删全部 .md 再解压」：用户上传的 `.md` 是源文件（清单记录），
    先删后解会把它误删；容器归档里缺某文档的 .md 时（容器重建后尚未解析），
    先删也会把 backend 已缓存的解析产物白白丢掉。改为「只覆盖回传命中项，
    其余保持不动」。

    注意：容器侧无 .md 时 ``collect_md_tar`` 仍返回**空的 tar.gz**（gzip
    header/trailer 使字节串非空），「tar_bytes 非空」不等于「有内容」；
    本实现只在命中过滤条件时写文件，无成员时自然什么都不做。
    """
    req_dir = Path(req_dir)
    req_dir.mkdir(parents=True, exist_ok=True)
    if not tar_bytes:
        return []
    uploaded = read_uploaded_manifest(req_dir)
    written: list[str] = []
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            name = Path(member.name).name
            if not name or Path(name).suffix.lower() != ".md":
                continue
            if name in uploaded:
                # 用户上传的 .md 是源文件，不能被容器解析产物覆盖
                continue
            if not _has_sibling_source(req_dir, Path(name).stem):
                continue  # 孤儿解析产物：源文件已被淘汰，丢弃不回传
            _extract_flat(tf, member, req_dir)
            written.append(name)
    return written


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
                # 清单 _uploaded.json 必须随快照一起持久化：它记录「哪些 .md
                # 是用户上传的源文件」，若缺失，恢复后用户上传的 .md 会被判为
                # 孤儿产物并在淘汰时被删除（数据丢失）。快照与目录是同一时刻
                # 的一致状态，整目录恢复不会产生「旧清单覆盖新文件集」的错配。
                if p.is_file():
                    tf.add(p, arcname=p.name)
    return buf.getvalue()


def extract_all_tar(req_dir: Path, tar_bytes: bytes) -> None:
    """清空目录后全量解压 tar（源文件 + .md + 上传清单一起覆盖）。

    整目录替换是「容器副本与 backend 完全一致」的实现基础：调用方无需再
    判断哪些文件该留、哪些是孤儿，一致性由构造保证。清单随快照恢复，
    保证恢复后「用户上传的 .md」判定仍然成立。
    """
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
        # 用户上传的 .md 源文档也是纯文本直读（清单判定），
        # 不能当成「解析产物」走下面的 md.exists() 分支（那是它自己）。
        is_uploaded_md = src.suffix.lower() == ".md" and is_uploaded_doc(req_dir, src)
        if is_plain_text or is_uploaded_md:
            # HTML / TXT / 用户上传的 MD 是纯文本，直接用 read_file 读取即可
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
