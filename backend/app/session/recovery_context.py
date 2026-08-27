"""中断轮次上下文保存点（平台侧）相关纯函数与常量。

职责
  - 把中断轮次观察到的语义正确事件（用户诉求 / assistant 文本 / 工具调用与
    结果标记）压缩为一段可安全复述的上下文叙述，供恢复会话时注入新进程，
    让设计智能体「接得上话」。
  - 关键约束：绝不包含 oh 进程内存里未闭合的工具调用原始消息，因此不会触发
    大模型接口 400 错误。
  - 同时承载若干会话级纯文本工具（系统提示词合并、日志行压缩、截断）与
    共享常量，这些被 supervisor 各模块复用。

本模块不依赖 ``SessionSupervisor`` 实例，可独立单测。
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from sqlalchemy import select

from app.models import ConversationTurn, TurnArtifact, TurnStatus

log = logging.getLogger(__name__)


# 工具调用护栏：注入系统提示词，约束模型不要发出空参数/必填字段缺失的
# 工具调用（openharness 0.1.9 对空参数静默降级为 {}，会触发
# 文件写入工具校验失败并拖长轮次耗时）。经追加系统提示词参数注入，
# 由池化智能体的提示词解析函数合并进最终系统提示词。
_TOOL_CALL_GUARD = (
    "# 工具调用规范（tool-call-guard）\n"
    "调用任何工具（如 write_file、edit_file、run_command 等）时，"
    "必须提供完整、非空的参数：所有必填字段都要有有效值，"
    "绝不允许发出空参数（空对象 {}）或缺失必填字段的工具调用。"
    "如果信息不足，先向用户询问或说明需要补充的内容，"
    "不要生成无效的工具调用。\n"
)

# 需求文档解析提示：注入系统提示词，告知模型如用户消息中标注了需求文档
#（pdf / docx / pptx / html）的路径，应调用 read-document 技能解析（产物
# 输出到与源文件同目录、同名 .md），并以解析内容为需求依据。需求文档真实
# 保存在工作区之外的 module 级独立用户资料目录中，具体绝对路径由用户消息
# 标注；清空工作区重新设计时不得删除该目录中的文件。
_REQUIREMENT_DOC_HINT = (
    "# 需求文档解析（requirement-doc-hint）\n"
    "如果用户消息中标注了需求说明文档的路径（pdf / docx / pptx / html），处理方式：\n"
    "- pdf / docx / pptx：调用 read-document 技能解析为 markdown——"
    "以标注的源文件路径作为技能输入，解析产物输出到与源文件同目录、同名 .md；\n"
    "- html / htm：纯文本，无需转换，直接用 read_file 读取源文件内容；\n"
    "- 读取解析出的内容后，以其作为设计需求依据。\n"
    "需求文档保存在会话工作区之外的独立用户资料目录（module 级 requirement-docs/ 下），"
    "清空工作区重新设计不会影响它们；任何时候都不得删除该目录及其中的任何文件。\n"
)

_EVENT_LOG_CHARS = 600  # 单事件摘要字段最大长度
_DELTA_LOG_CHARS = 4000  # assistant_delta 累积 flush 阈值


def _merge_system_prompt(args: list[str], marker: str, section: str) -> list[str]:
    """幂等地把一段系统提示词合并进 --append-system-prompt 的值。

    click/typer 对重复的 --append-system-prompt 是后者覆盖前者，因此必须
    合并进已有参数值（技能提示词）之后，而不是新增第二个参数对——否则
    本地进程模式透传时技能提示词会被整段覆盖。含 marker 标记则跳过。
    """
    for i, a in enumerate(args):
        if (
            a == "--append-system-prompt"
            and i + 1 < len(args)
            and marker in args[i + 1]
        ):
            return args
    idx = next((i for i, a in enumerate(args) if a == "--append-system-prompt"), -1)
    if idx >= 0 and idx + 1 < len(args):
        args[idx + 1] = f"{args[idx + 1]}\n\n{section}"
    else:
        args += ["--append-system-prompt", section]
    return args


def _clip_text(text: str | None, limit: int = _EVENT_LOG_CHARS) -> str:
    """单行化（换行转空格）并截断，保证会话日志行结构完整。"""
    if not text:
        return ""
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[:limit] + f"...(+{len(flat) - limit})"


def _event_log_line(event) -> str | None:
    """将协议事件压缩为一行日志摘要；高频状态镜像返回 None（跳过）。"""
    t = event.type
    if t == "assistant_complete":
        # 消息全文已由事件泵的 assistant_delta 累积日志覆盖（delta_buf flush /
        # complete 分支补打），此处返回 None，避免同一消息打印两次。
        return None
    if t == "tool_started":
        args = _clip_text(json.dumps(event.tool_input or {}, ensure_ascii=False))
        return f"[oh-tool] start {event.tool_name} {args}"
    if t == "tool_completed":
        return (
            f"[oh-tool] end {event.tool_name} is_error={event.is_error} "
            f"{_clip_text(event.output)}"
        )
    if t == "error":
        return f"[oh-error] {_clip_text(event.message)}"
    if t == "ready":
        return "[oh-event] ready"
    if t == "line_complete":
        return "[oh-event] line_complete"
    if t == "modal_request":
        modal = event.modal or {}
        return (
            f"[oh-event] modal_request kind={modal.get('kind')} "
            f"rid={modal.get('request_id')}"
        )
    if t == "shutdown":
        return "[oh-event] shutdown"
    return None  # state_snapshot/tasks_snapshot/transcript_item 等镜像：跳过


def _build_recovered_context(
    events: list[dict[str, Any]], assistant_text: str | None, has_artifact: bool
) -> str | None:
    """把中断轮次的平台侧事件快照拼成一段可安全复述的上下文叙述。

    目的：恢复会话时，把这段文本作为内部指令注入新进程，让 openharness /
    设计智能体「接得上话」——知道上一个任务是什么、做到哪了。

    关键约束：只复述语义正确的事件（用户诉求、助手文本、工具调用与
    结果标记），**绝不**包含 oh 进程内存里未闭合的工具调用原始消息，因此
    不会触发大模型接口 400 错误。返回空表示该轮无任何可复述内容（无需注入）。
    """
    if not events and not assistant_text:
        return None
    lines = [
        "上下文续接提示（系统内部指令，非用户输入）：上一轮对话因中断或异常"
        "未能正常收尾，当时正在进行以下任务，请基于已有工作区产物接着完成，"
        "不要从头重做：",
    ]
    for ev in events:
        if ev.get("role") == "user":
            lines.append(f"• 用户诉求：{_clip_text(ev.get('text'), 800)}")
        elif ev.get("role") == "tool" and ev.get("kind") == "call":
            lines.append(f"• 已调用工具：{ev.get('tool')}")
        elif ev.get("role") == "tool" and ev.get("kind") == "result":
            state = "失败" if ev.get("is_error") else "已完成"
            lines.append(f"• 工具结果（{state}）：{ev.get('tool')}")
    if assistant_text:
        lines.append(f"• 助手已回复摘要：{_clip_text(assistant_text, 1500)}")
    if has_artifact:
        lines.append("• 上一轮已在工作区生成产物（如 HTML 文件），可直接在其基础上继续。")
    return "\n".join(lines)


async def _load_recovery_context(
    live: Any, db: Any
) -> str | None:
    """读取最近一个被中断/超时/崩溃轮次的平台侧保存点，拼成续接上下文。

    只取「最近一轮带恢复上下文」的轮次（状态为 INTERRUPTED / TIMED_OUT /
    FAILED）；若该轮没有任何可复述事件（恢复上下文为空/解析失败）则返回空
    （不注入）。这样恢复时设计智能体能接上上一个任务，而不依赖 oh 不落盘
    的轮次。
    """
    try:
        conv_id = uuid.UUID(str(live.sid))
    except (ValueError, AttributeError):
        return None
    try:
        rows = (
            await db.execute(
                select(ConversationTurn)
                .where(
                    ConversationTurn.conversation_id == conv_id,
                    ConversationTurn.status.in_(  # type: ignore[attr-defined]
                        [
                            TurnStatus.INTERRUPTED,
                            TurnStatus.TIMED_OUT,
                            TurnStatus.FAILED,
                        ]
                    ),
                    ConversationTurn.recovered_context.is_not(None),  # type: ignore[attr-defined]
                )
                .order_by(ConversationTurn.turn_index.desc())
                .limit(1)
            )
        ).scalars().all()
    except Exception as exc:
        log.warning("load recovery context failed (sid=%s): %s", live.sid, exc)
        return None
    if not rows:
        return None
    turn = rows[0]
    try:
        events: list[dict[str, Any]] = json.loads(turn.recovered_context or "[]")
    except Exception:
        return None
    # 该轮是否已在工作区生成产物（曾登记过 artifact）→ 提示「可在成品上继续」。
    # artifact 经 TurnArtifact 关联存储，这里用轻量计数判断，失败则忽略（不影响续接）。
    has_artifact = False
    try:
        cnt = (
            await db.execute(
                select(TurnArtifact.id)
                .where(TurnArtifact.conversation_id == turn.conversation_id)
                .where(TurnArtifact.turn_index == turn.turn_index)
                .limit(1)
            )
        ).first()
        has_artifact = cnt is not None
    except Exception as exc:
        log.warning("recovery artifact check failed (sid=%s): %s", live.sid, exc)
    ctx = _build_recovered_context(events, turn.assistant_text, has_artifact)
    return ctx
