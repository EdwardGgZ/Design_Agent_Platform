"""会话诊断日志 —— 按 session id 落盘 workspace/logs/{sid}.log，供后端调试。"""

from __future__ import annotations

import errno
import logging
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

MAX_OPEN_FILES = 64

# sid 只允许安全字符（uuid / derive id），防路径穿越
_SAFE_SID = re.compile(r"^[0-9a-zA-Z\-_.]+$")

DEFAULT_LOG_READ_BYTES = 128 * 1024
MAX_LOG_READ_BYTES = 1024 * 1024
DEFAULT_LOG_TAIL_LINES = 500


class SessionLogNotFound(FileNotFoundError):
    """会话日志不存在、已被清理或不是普通文件。"""


class SessionLogOffsetError(ValueError):
    """读取起点超出日志文件当前大小。"""


@dataclass(frozen=True)
class SessionLogPage:
    content: str
    start_offset: int
    end_offset: int
    file_size: int

    @property
    def has_earlier(self) -> bool:
        return self.start_offset > 0

    @property
    def has_more(self) -> bool:
        return self.end_offset < self.file_size


class SessionFileLog:
    """按 session id 追加写入的会话诊断日志（磁盘持久化）。"""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._handles: dict[str, object] = {}
        # sid → 池容器名：会话日志行据此附加 [pool=容器名] 标识（非池模式为空）
        self._pool_bindings: dict[str, str] = {}

    def _path(self, sid: str) -> Path:
        return self._root / f"{sid}.log"

    def _ensure_dir(self) -> None:
        try:
            self._root.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001 — best-effort
            log.warning("创建会话日志目录失败 %s: %s", self._root, exc)

    def _get_handle(self, sid: str) -> object | None:
        if sid in self._handles:
            return self._handles[sid]
        self._ensure_dir()
        if len(self._handles) >= MAX_OPEN_FILES:
            # 关闭最旧句柄，防长期运行句柄泄漏
            old = next(iter(self._handles))
            try:
                self._handles.pop(old).close()
            except Exception:  # noqa: BLE001
                pass
        try:
            fh = open(self._path(sid), "a", encoding="utf-8", buffering=1)
        except Exception as exc:  # noqa: BLE001 — best-effort
            log.warning("打开会话日志失败 %s: %s", sid, exc)
            return None
        self._handles[sid] = fh
        return fh

    def append(self, sid: str, level: str, message: str) -> None:
        """追加一行 ``ISO时间 [LEVEL] [pool=容器名] message`` 到会话日志文件。"""
        if not _SAFE_SID.match(sid):
            return
        fh = self._get_handle(sid)
        if fh is None:
            return
        # 会话诊断日志使用容器本地时间（由镜像 TZ=Asia/Shanghai 控制），便于按
        # 本地时区排查；跟随容器时区配置，无需硬编码。
        ts = datetime.now().isoformat(timespec="milliseconds")
        try:
            fh.write(f"{ts} [{level.upper()}] {self._pool_tag(sid)}{message}\n")
        except Exception as exc:  # noqa: BLE001 — best-effort
            log.warning("写入会话日志失败 %s: %s", sid, exc)

    def bind_container(self, sid: str, container_name: str) -> None:
        """登记会话当前所在池容器（日志行据此附加 ``[pool=容器名]``）。

        仅预暖池模式有效：会话换容器时 supervisor 以新容器名重新登记
        （覆盖旧值）；非池模式不调用，日志保持无 pool 字段。
        """
        if container_name and _SAFE_SID.match(sid):
            self._pool_bindings[sid] = container_name

    def unbind_container(self, sid: str) -> None:
        """清除会话的容器登记（容器归还/会话终结时调用，幂等）。"""
        self._pool_bindings.pop(sid, None)

    def _pool_tag(self, sid: str) -> str:
        name = self._pool_bindings.get(sid)
        return f"[pool={name}] " if name else ""

    def close(self, sid: str) -> None:
        """关闭会话日志文件句柄（会话终结/驱逐时调用）。"""
        self._pool_bindings.pop(sid, None)
        fh = self._handles.pop(sid, None)
        if fh is None:
            return
        try:
            fh.close()
        except Exception:  # noqa: BLE001
            pass

    def close_all(self) -> None:
        """关闭全部句柄（网关关闭时调用）。"""
        for sid, fh in list(self._handles.items()):
            try:
                fh.close()
            except Exception:  # noqa: BLE001
                pass
        self._handles.clear()
        self._pool_bindings.clear()


# 模块级单例：根目录取 settings.workspace_root/logs
def _default_root() -> Path:
    from app.config import settings

    return settings.workspace_root / "logs"


_file_log = SessionFileLog(_default_root())


def _read_tail(fh, file_size: int, tail_lines: int, max_bytes: int) -> tuple[int, bytes]:
    position = file_size
    remaining = max_bytes
    newline_count = 0
    chunks: list[bytes] = []
    while position > 0 and remaining > 0 and newline_count <= tail_lines:
        read_size = min(64 * 1024, position, remaining)
        position -= read_size
        fh.seek(position)
        chunk = fh.read(read_size)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
        newline_count += chunk.count(b"\n")

    data = b"".join(reversed(chunks))
    start_offset = file_size - len(data)
    if start_offset > 0:
        first_newline = data.find(b"\n")
        if first_newline >= 0:
            start_offset += first_newline + 1
            data = data[first_newline + 1:]

    lines = data.splitlines(keepends=True)
    if len(lines) > tail_lines:
        data = b"".join(lines[-tail_lines:])
        start_offset = file_size - len(data)
    return start_offset, data


def read_session_log(
    sid: str,
    *,
    tail_lines: int | None = None,
    offset: int | None = None,
    max_bytes: int = DEFAULT_LOG_READ_BYTES,
) -> SessionLogPage:
    """读取单个会话日志的有界文本片段。"""
    if not _SAFE_SID.fullmatch(sid):
        raise ValueError("非法会话 ID")
    if max_bytes < 1:
        raise ValueError("max_bytes 必须大于 0")
    max_bytes = min(max_bytes, MAX_LOG_READ_BYTES)
    lines = DEFAULT_LOG_TAIL_LINES if tail_lines is None else tail_lines
    if lines < 1:
        raise ValueError("tail_lines 必须大于 0")

    path = _default_root() / f"{sid}.log"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ELOOP):
            raise SessionLogNotFound(str(sid)) from exc
        raise

    with os.fdopen(fd, "rb") as fh:
        file_stat = os.fstat(fh.fileno())
        if not stat.S_ISREG(file_stat.st_mode):
            raise SessionLogNotFound(str(sid))
        file_size = file_stat.st_size

        if offset is not None:
            if offset < 0:
                raise SessionLogOffsetError("offset 不能小于 0")
            if offset > file_size:
                raise SessionLogOffsetError("offset 超出日志范围")
            start_offset = offset
            fh.seek(start_offset)
            data = fh.read(min(max_bytes, file_size - start_offset))
        else:
            start_offset, data = _read_tail(fh, file_size, lines, max_bytes)

    return SessionLogPage(
        content=data.decode("utf-8", errors="replace"),
        start_offset=start_offset,
        end_offset=start_offset + len(data),
        file_size=file_size,
    )


def log_event(sid: str, level: str, message: str) -> None:
    """同步写一条会话诊断日志（生命周期事件用，best-effort）。"""
    try:
        _file_log.append(sid, level, message)
    except Exception:  # noqa: BLE001
        pass


def close_session_log(sid: str) -> None:
    """关闭会话日志句柄。"""
    try:
        _file_log.close(sid)
    except Exception:  # noqa: BLE001
        pass


def close_all_session_logs() -> None:
    """关闭全部句柄（网关关闭）。"""
    try:
        _file_log.close_all()
    except Exception:  # noqa: BLE001
        pass


def bind_container(sid: str, container_name: str) -> None:
    """登记会话当前所在池容器（supervisor spawn 时调用，best-effort）。"""
    try:
        _file_log.bind_container(sid, container_name)
    except Exception:  # noqa: BLE001
        pass


def unbind_container(sid: str) -> None:
    """清除会话容器登记（容器归还/会话终结时调用，幂等，best-effort）。"""
    try:
        _file_log.unbind_container(sid)
    except Exception:  # noqa: BLE001
        pass


def cleanup_old_logs(retention_days: int) -> int:
    """删除超过保留天数未更新的会话日志文件（best-effort，返回删除数）。

    保留判定用文件最后修改时间：活跃会话持续写入不会被误删；停更超期
    （COLD / 已删除会话）的文件被清理。会话日志仅供排查，不随会话删除。
    """
    if retention_days <= 0:
        return 0
    removed = 0
    cutoff = datetime.now().timestamp() - retention_days * 86400
    try:
        root = _default_root()
        if not root.exists():
            return 0
        for p in root.glob("*.log"):
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
                    removed += 1
            except OSError:
                continue
    except OSError:
        pass
    return removed
