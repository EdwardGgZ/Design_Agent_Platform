"""协议适配器 —— 子进程行流 ↔ 类型化事件/日志队列。

职责
  - stdout 读取：OHJSON: 前缀 → BackendEvent → events 队列
  - 非前缀行 → 诊断日志 → logs 队列（由日志写入器写入 Redis）
  - 客户端操作编码为裸 JSON FrontendRequest → stdin 写入

健壮性
  - 畸形 JSON 或未识别 type 不崩溃，行被记录并跳过
  - 有效载荷超限（> backend_event_max_bytes）→ 拒绝并截断到日志流
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from typing import TYPE_CHECKING

from app.config import settings
from app.core.protocol import OHJSON_PREFIX, BackendEvent, FrontendRequest

if TYPE_CHECKING:
    from app.runtime.factory import BackendRuntime

log = logging.getLogger(__name__)

_LOG_LINE_MAX = 8192  # 非协议日志行最大长度
_RECENT_LOG_MAX = 60  # 启动失败诊断保留的最近日志行数


class ProtocolAdapter:
    """桥接子进程的行流到类型化事件/日志队列。"""

    def __init__(self, process: "BackendRuntime") -> None:
        self._process = process
        self.events: asyncio.Queue[BackendEvent | None] = asyncio.Queue()
        self.logs: asyncio.Queue[str | None] = asyncio.Queue()
        self._reader: asyncio.Task[None] | None = None
        # 最近诊断日志 ring buffer：oh 在 ready 前退出（如 --resume
        # 找不到快照 → "Session not found"）时，_await_ready 报错可携带
        # 最近输出，帮助定位启动失败的真实原因。
        self._recent_logs: deque[str] = deque(maxlen=_RECENT_LOG_MAX)

    def recent_log_text(self, max_lines: int = 40) -> str:
        """最近诊断日志（join 后的文本），供启动失败时附在错误消息中。"""
        lines = list(self._recent_logs)[-max_lines:]
        if not lines:
            return "(no output)"
        return "\n".join(lines)

    async def start(self) -> None:
        self._reader = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        """主读取循环：从 stdout_lines 逐行读取、分类、入队。"""
        try:
            while True:
                line = await self._process.stdout_lines.get()
                if line is None:
                    await self.events.put(None)
                    await self.logs.put(None)
                    return
                await self._handle_line(line)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("适配器读取循环异常: %s", exc)
            await self.events.put(None)
            await self.logs.put(None)

    async def _handle_line(self, line: str) -> None:
        """单行处理：OHJSON 事件 vs 诊断日志。"""
        if line.startswith(OHJSON_PREFIX):
            payload = line[len(OHJSON_PREFIX):]
            if len(payload) > settings.backend_event_max_bytes:
                log.warning(
                    "OHJSON 有效载荷超限(%d > %d 字节)，已拒绝",
                    len(payload), settings.backend_event_max_bytes,
                )
                await self.logs.put(
                    f"[超限事件已拒绝: {len(payload)} bytes] "
                    + payload[:_LOG_LINE_MAX]
                )
                return
            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                log.warning("畸形 OHJSON 行，路由到日志: %r", line[:200])
                await self.logs.put(line[:_LOG_LINE_MAX])
                return
            try:
                event = BackendEvent.model_validate(data)
            except Exception as exc:
                log.warning("BackendEvent 校验失败(%s)，透传原始数据", exc)
                event = BackendEvent(type=str(data.get("type", "unknown")), **{
                    k: v for k, v in data.items() if k != "type"
                })
            await self.events.put(event)
        else:
            line = line[:_LOG_LINE_MAX]
            self._recent_logs.append(line)
            await self.logs.put(line)

    async def _write(self, request: FrontendRequest) -> None:
        """写入裸 JSON 到 stdin。"""
        await self._process.write_line(request.model_dump_json(exclude_none=True))

    async def submit_line(self, line: str, images: list[dict] | None = None) -> None:
        await self._write(FrontendRequest(
            type="submit_line",
            line=line,
            images=images or [],
        ))

    async def interrupt(self) -> None:
        await self._write(FrontendRequest(type="interrupt"))

    async def shutdown(self) -> None:
        await self._write(FrontendRequest(type="shutdown"))

    async def respond_permission(
        self, request_id: str, allowed: bool, reply: str | None = None,
    ) -> None:
        await self._write(FrontendRequest(
            type="permission_response",
            request_id=request_id,
            allowed=allowed,
            permission_reply=reply,
        ))

    async def respond_question(self, request_id: str, answer: str) -> None:
        await self._write(FrontendRequest(
            type="question_response", request_id=request_id, answer=answer,
        ))

    async def stop(self) -> None:
        if self._reader is not None:
            self._reader.cancel()
            try:
                await self._reader
            except (asyncio.CancelledError, Exception):
                pass
