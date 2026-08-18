"""oh 原生协议模型 —— ``oh --backend-only`` 子进程的 JSON 行协议。

协议规范
  - 上游定义在 ``openharness.ui.protocol``，此处不直接引用（跨进程边界隔离）
  - 采用宽松 ``extra="allow"`` 模型，Unknown 事件类型透明透传
  - ``OHJSON:`` 前缀为 stdout 协议事件标记，其余行为诊断日志

协议事件约定（session-acceptance-hardening D1）:
  - ``assistant_delta``: 增量流式块（仅提示性，非权威）
  - ``assistant_complete``: 权威最终全文，**覆写**所有增量累积内容
  - 消费者**禁止**拼接 delta 和 complete 文本
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

# stdout 行前缀，区分协议事件与普通诊断日志行
OHJSON_PREFIX = "OHJSON:"


class BackendEvent(BaseModel):
    """oh 子进程发出的协议事件。

    ``extra="allow"``：协议字段增加时不会丢弃数据。
    ``type`` 为普通 str（非 Literal），未知类型仍可解析并透传给客户端。
    """

    model_config = ConfigDict(extra="allow")

    type: str
    # 常用可选字段
    message: str | None = None
    item: dict[str, Any] | None = None
    state: dict[str, Any] | None = None
    tasks: list[dict[str, Any]] | None = None
    mcp_servers: list[dict[str, Any]] | None = None
    bridge_sessions: list[dict[str, Any]] | None = None
    commands: list[str] | None = None
    modal: dict[str, Any] | None = None
    tool_name: str | None = None
    tool_input: dict[str, Any] | None = None
    output: str | None = None
    is_error: bool | None = None
    todo_markdown: str | None = None
    plan_mode: str | None = None
    compact_phase: str | None = None
    compact_trigger: str | None = None
    attempt: int | None = None
    select_options: list[dict[str, Any]] | None = None
    swarm_teammates: list[dict[str, Any]] | None = None
    swarm_notifications: list[dict[str, Any]] | None = None


class FrontendRequest(BaseModel):
    """写入子进程 stdin 的请求（裸 JSON，无前缀）。

    仅建模会话服务需要发送的请求类型。上游 FrontendRequest 支持更多类型
    （list_sessions、select_command…），这些仅用于 TUI 场景。
    """

    model_config = ConfigDict(extra="allow")

    type: str
    line: str | None = None
    request_id: str | None = None
    allowed: bool | None = None
    permission_reply: str | None = None
    answer: str | None = None
    images: list[dict[str, Any]] = Field(default_factory=list)


# BackendEvent.type → WS 帧类型映射（适配器调用）
EVENT_TO_FRAME: dict[str, str] = {
    "ready": "session_ready",
    "assistant_delta": "delta",
    "assistant_complete": "delta",
    "tool_started": "tool_start",
    "tool_completed": "tool_end",
    "todo_update": "todo",
    "line_complete": "turn_complete",
    "modal_request": "approval_request",
    "error": "turn_error",
    "state_snapshot": "state_snapshot",
    "tasks_snapshot": "tasks_snapshot",
    "transcript_item": "transcript",
    "compact_progress": "compact_progress",
    "plan_mode_change": "plan_mode_change",
    "swarm_status": "swarm_status",
    "shutdown": "backend_shutdown",
}


def frame_type_for(event_type: str) -> str:
    """返回后端事件类型对应的 WS 帧类型。

    未知事件类型映射到通用 ``event`` 帧（携带原始事件全部 JSON），
    确保协议扩展被透传而非丢弃（spec D2）。
    """
    return EVENT_TO_FRAME.get(event_type, "event")


__all__ = [
    "OHJSON_PREFIX",
    "BackendEvent",
    "FrontendRequest",
    "EVENT_TO_FRAME",
    "frame_type_for",
]
