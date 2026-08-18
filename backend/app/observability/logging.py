"""基于 structlog 的结构化 JSON 日志（镜像 service/app/observability/logging.py）。"""

from __future__ import annotations

import logging
import re
import sys

import structlog

_CONFIGURED = False

# 在任何日志输出中遮蔽 API 密钥（SS-11）：WS 客户端通过 ``?api_key=...`` 传递
# 查询参数（浏览器无法设置 WS 头部），因此任何被记录的 URL/查询都可能泄露凭证。
_API_KEY_RE = re.compile(r"(api[_-]?key['\"]?\s*[=:]\s*['\"]?)([^&'\"\s]+)", re.IGNORECASE)


def mask_api_key(text: str) -> str:
    """将任意 ``api_key=<value>`` 出现替换为 ``api_key=***``。"""
    return _API_KEY_RE.sub(r"\1***", text)


def _mask_secrets_processor(logger, method_name, event_dict):
    """structlog 处理器：对每个字符串字段中的 api_key 值进行脱敏。"""
    for key, value in event_dict.items():
        if isinstance(value, str):
            event_dict[key] = mask_api_key(value)
    return event_dict


class _MaskSecretsFilter(logging.Filter):
    """stdlib logging 过滤器：对格式化消息中的 api_key 值进行脱敏。"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            if "api" in msg.lower():
                record.msg = mask_api_key(msg)
                record.args = ()
        except Exception:
            pass
        return True


def _configure_uvicorn_access_log() -> None:
    """为 uvicorn.access 配置独立的 handler，防止 structlog 污染其格式化器。

    structlog.configure() 会全局重写 logging 处理器链，但 uvicorn.access
    的 DefaultAccessLogFormatter 依赖 ``%(client_addr)s %(request_line)s
    %(status_code)s`` 五元组格式。若不显式重置，格式字符串中的 % 占位符
    会被替换为 structlog 的事件字典键，导致 ``ValueError``。
    """
    access_logger = logging.getLogger("uvicorn.access")
    access_logger.handlers.clear()
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(
        logging.Formatter(
            "%(asctime)s  %(levelname)-8s %(message)s",
            datefmt="%H:%M:%S",
        )
    )
    access_logger.addHandler(h)
    access_logger.addFilter(_MaskSecretsFilter())
    access_logger.propagate = False


def configure_logging(level: str = "INFO") -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return
    log_level = getattr(logging, level, logging.INFO)
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=log_level)
    logging.getLogger().addFilter(_MaskSecretsFilter())

    # 在 structlog.configure 之前配置 uvicorn.access，避免其
    # DefaultAccessLogFormatter 的五元组格式被 structlog 覆盖。
    _configure_uvicorn_access_log()

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            _mask_secrets_processor,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
    _CONFIGURED = True  # pyright: ignore[reportConstantRedefinition]


def get_logger(name: str | None = None):
    return structlog.get_logger(name) if name else structlog.get_logger()


def bind_session_context(session_id: str | None = None, login_name: str | None = None) -> None:
    ctx: dict[str, object] = {}
    if session_id is not None:
        ctx["session_id"] = str(session_id)
    if login_name is not None:
        ctx["login_name"] = login_name
    if ctx:
        structlog.contextvars.bind_contextvars(**ctx)
