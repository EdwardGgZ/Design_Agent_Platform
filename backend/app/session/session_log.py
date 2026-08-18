"""会话诊断日志 —— 按 session id 落盘 workspace/logs/{sid}.log，供后端调试。"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)

MAX_OPEN_FILES = 64

# sid 只允许安全字符（uuid / derive id），防路径穿越
_SAFE_SID = re.compile(r"^[0-9a-zA-Z\-_.]+$")


class SessionFileLog:
    """按 session id 追加写入的会话诊断日志（磁盘持久化）。"""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._handles: dict[str, object] = {}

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
        """追加一行 ``ISO时间 [LEVEL] message`` 到会话日志文件。"""
        if not _SAFE_SID.match(sid):
            return
        fh = self._get_handle(sid)
        if fh is None:
            return
        ts = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        try:
            fh.write(f"{ts} [{level.upper()}] {message}\n")
        except Exception as exc:  # noqa: BLE001 — best-effort
            log.warning("写入会话日志失败 %s: %s", sid, exc)

    def close(self, sid: str) -> None:
        """关闭会话日志文件句柄（会话终结/驱逐时调用）。"""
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


# 模块级单例：根目录取 settings.workspace_root/logs
def _default_root() -> Path:
    from app.config import settings

    return settings.workspace_root / "logs"


_file_log = SessionFileLog(_default_root())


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
