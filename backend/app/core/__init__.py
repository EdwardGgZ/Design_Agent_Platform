"""核心抽象层 —— oh 协议模型 + 适配器 + 产物定位 + 凭证解析。

子模块:
  protocol.py    : oh --backend-only 原生协议模型（Pydantic）
  adapter.py     : 子进程行流 ↔ 类型化事件队列的桥接器
  artifacts.py   : 按会话类型定位轮次产物（输出标记 / 扩展名探测 + ffprobe 视频元数据）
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
    ArtifactMeta,
    locate_output_file,
    probe_output,
    probe_output_async,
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
    "ArtifactMeta",
    "locate_output_file",
    "probe_output",
    "probe_output_async",
    "resolve_provider_credential",
]
