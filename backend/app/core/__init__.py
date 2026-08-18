"""核心抽象层 —— oh 协议模型 + 适配器 + 产物定位 + 凭证解析。

子模块:
  protocol.py    : oh --backend-only 原生协议模型（Pydantic）
  adapter.py     : 子进程行流 ↔ 类型化事件队列的桥接器
  artifacts.py   : 按轮对话产物定位（MP4 输出文件识别 + ffprobe 探测）
  credentials.py : 节点级 LLM 凭证解析（每次 spawn 即时读取，无缓存）
"""

from app.core.protocol import (
    OHJSON_PREFIX,
    BackendEvent,
    FrontendRequest,
    EVENT_TO_FRAME,
    frame_type_for,
)
from app.core.adapter import ProtocolAdapter
from app.core.artifacts import (
    OutputNotFoundError,
    VideoMeta,
    locate_output_file,
    probe_mp4,
    probe_mp4_async,
)
from app.core.credentials import resolve_provider_credential

__all__ = [
    "OHJSON_PREFIX",
    "BackendEvent",
    "FrontendRequest",
    "EVENT_TO_FRAME",
    "frame_type_for",
    "ProtocolAdapter",
    "OutputNotFoundError",
    "VideoMeta",
    "locate_output_file",
    "probe_mp4",
    "probe_mp4_async",
    "resolve_provider_credential",
]
