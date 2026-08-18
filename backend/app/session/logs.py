"""会话诊断日志 —— 按 session id 落盘 workspace/logs/{sid}.log，仅供后端调试。"""

from __future__ import annotations

import logging

from app.session import session_log

log = logging.getLogger(__name__)


# ── 模块级接口（supervisor / pool agent 调用）───────────────────────


async def append_log(session_id: str, line: str, level: str = "info") -> None:
    """将一行诊断日志写入会话日志文件。"""
    session_log.log_event(session_id, level, line)


async def log_event(session_id: str, level: str, message: str) -> None:
    """记录一条生命周期事件到会话日志文件。"""
    session_log.log_event(session_id, level, message)


async def clear_logs(session_id: str) -> None:
    """会话终结钩子：关闭日志文件句柄（文件本身保留，供事后排查）。"""
    session_log.close_session_log(session_id)


async def close_client() -> None:
    """网关关闭钩子：关闭全部日志文件句柄。"""
    session_log.close_all_session_logs()
