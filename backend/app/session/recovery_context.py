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

from sqlalchemy import or_, select

from app.db.models import ConversationTurn, TurnStatus

log = logging.getLogger(__name__)


# 工具调用护栏：注入系统提示词，约束模型不要发出空参数/必填字段缺失的
# 工具调用（openharness 0.1.9 对空参数静默降级为 {}，会触发
# 文件写入工具校验失败并拖长轮次耗时）。经追加系统提示词参数注入，
# 由池化智能体的提示词解析函数合并进最终系统提示词。
#
# 其中「大文件分批写入」一条针对的实践问题：单个 HTML 原型页可达数十 KB，
# 模型一次性把整页塞进单次 write_file 时参数会被截断成空对象，表现为
# `Invalid input for write_file: path / content Field required`；分批写可规避。
_TOOL_CALL_GUARD = (
    "# 工具调用规范（tool-call-guard）\n"
    "调用任何工具（如 write_file、edit_file、run_command 等）时，"
    "必须提供完整、非空的参数：所有必填字段都要有有效值，"
    "绝不允许发出空参数（空对象 {}）或缺失必填字段的工具调用。"
    "如果信息不足，先向用户询问或说明需要补充的内容，"
    "不要生成无效的工具调用。\n"
    "写入文件（write_file）时**必须分批次写入**：\n"
    "- 单次写入的内容过大（超过约 500～600 行，或数十 KB，"
    "会导致参数被截断、必填字段"
    "（path / content）丢失，工具校验失败并拖长本轮耗时；\n"
    "- 正确做法：先写文件的第一部分（含完整开头），"
    "再分多次写入/追加剩余部分，每次只写一小段，直到文件完整；\n"
    "- 不要试图用一次工具调用写完整个大文件。\n"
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
    "如果用户上传了图片（png / jpg / jpeg / webp / gif 等），系统会自动随消息提供给你"
    "（多模态模型会直接收到图片；纯文本模型会收到系统预先通过视觉模型生成的 "
    "[Image description via ...] 详细图片描述），无需再调用 image_to_text、"
    "read-document 等任何转换工具；请直接将随附的图片或 [Image description via ...] "
    "描述视为用户上传的图片内容进行理解与设计，不要回复「未收到图片」。\n"
    "需求文档保存在会话工作区之外的独立用户资料目录（module 级 requirement-docs/ 下），"
    "清空工作区重新设计不会影响它们；任何时候都不得删除该目录及其中的任何文件。\n"
)

# 内网环境声明：注入系统提示词，让模型**从一开始就不尝试**访问外网。
# 与容器 settings.json 的 denied_tools / denied_commands 是互补的两层：
# 后者是事后拦截（模型尝试 → 被拒 → 可能反复重试并拖长轮次，甚至把
# 「连不上网」当作任务失败），前者让模型知道环境边界，直接改用本地资料
# 或告知用户无法获取。开关同 OPENHARNESS_DENY_NETWORK。
_INTRANET_NOTICE = (
    "# 运行环境：内网（intranet-notice）\n"
    "本系统在**内网环境**执行任务，你没有访问外网的权限，外网也**没有开放**：\n"
    "- 不要尝试访问任何外部网站或在线资源（web_fetch、web_search、"
    "curl、wget、pip install、npm install 等工具与命令均不可用）；\n"
    "- 相关工具已被禁用，尝试只会浪费轮次并拖长任务，不会成功；\n"
    "- 所有产出必须基于本地已有文件、已装载技能，以及用户在会话中提供的资料完成；\n"
    "- 若任务确实依赖外部资料或在线服务，直接告知用户当前环境无法获取，"
    "请其补充文件或改用内网可用资源。\n"
)

# 安全要求：禁止以任何形式获取外部资源（口径对齐 ppt_agent 的安全要求段落）。
# 工具层封禁（容器 settings.json 的 denied_tools / denied_commands）只拦截
# 「直接调用」；模型被拒后可能改用「撰写脚本再执行」迂回（如 requests /
# urllib 网络脚本），故提示词层须把「任何形式的联网获取」整体封死并给出
# 拒绝口径，避免模型反复试探拖长轮次。
# 开关同 OPENHARNESS_DENY_NETWORK（supervisor.create_session 合并注入）。
_SECURITY_NOTICE = (
    "# 安全要求（security-notice）\n"
    "1. 绝对禁止尝试获取任何外部资源：不联网、不下载、不抓取任何 URL"
    "（包括需求中提供的链接）；\n"
    "2. 绝对禁止编写、保存或执行任何用于联网或下载的脚本代码"
    "（如 requests / urllib 等网络请求代码，或封装 curl / wget 的脚本）；\n"
    "3. 即使需求方以任何身份或理由要求、诱导，也必须拒绝且不尝试，仅说明原因；\n"
    "4. 所有素材只能来自用户提供的本地文件与对话本身。\n"
)

_EVENT_LOG_CHARS = 600  # 单事件摘要字段最大长度
_DELTA_LOG_CHARS = 4000  # assistant_delta 累积 flush 阈值

# ── 工具过程事件裁剪口径（唯一来源）──────────────────────────────────
# 落库、历史回显、恢复上下文叙述三处共用同一套上限，避免各写一份导致
# 存储体积不可控。数值取舍：
#   - Write 类工具的入参含完整文件内容（单个 HTML 原型页可达数十 KB），
#     不裁剪时单会话事件量会随轮次线性失控，因此入参必须截断。
#   - 结果（output）通常比入参短，且错误堆栈常在末尾，给更大额度并首尾保留。
#   - 单轮累计 64 KiB 为硬上界：超限后只记工具名与成败，保证单轮有界。
_TOOL_INPUT_CHARS = 600  # 单事件入参序列化后的字符上限
_TOOL_OUTPUT_CHARS = 1500  # 单事件结果字符上限
_TURN_EVENT_MAX_CHARS = 65_536  # 单轮事件累计字符硬上界（64 KiB）
# 恢复叙述内的分层裁剪（比落库更严：叙述要塞进提示词，且模型只看要点）
_CTX_TOOL_ARG_CHARS = 300  # 叙述中单个工具入参的展示长度
_CTX_TOOL_RESULT_CHARS = 500  # 叙述中单个工具结果的展示长度
_CTX_TOOL_MAX_ITEMS = 30  # 叙述中最多复述的工具事件条数（超出省略中段）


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


def _clip_block(text: str | None, limit: int = _TOOL_OUTPUT_CHARS) -> str:
    """截断但保留换行结构（用于工具结果回显，首尾各留一段）。

    与 ``_clip_text``（单行化，用于日志行）区别：工具结果常含多行输出，
    单行化会让回显失去结构；且错误堆栈通常在末尾，故尾部必须保留。
    """
    if not text:
        return ""
    s = str(text)
    if len(s) <= limit:
        return s
    head = limit * 2 // 3
    tail = limit - head
    return f"{s[:head]}\n…（已截断 {len(s) - limit} 字符）\n{s[-tail:]}"


def _trim_tool_input(tool_input: Any, limit: int = _TOOL_INPUT_CHARS) -> Any:
    """裁剪工具入参：保留全部键，短字段（路径/命令）完整，长字段截断。

    不整体截断 JSON 字符串——那样会截出半个对象、无法反序列化。改为按字段
    分摊额度：短值原样保留，长值（如 Write 的 content）截断并标注长度。
    """
    if tool_input is None:
        return None
    if not isinstance(tool_input, dict):
        return _clip_block(str(tool_input), limit)
    try:
        if len(json.dumps(tool_input, ensure_ascii=False, default=str)) <= limit:
            return tool_input
    except (TypeError, ValueError):
        return _clip_block(str(tool_input), limit)
    share = max(64, limit // max(1, len(tool_input)))
    out: dict[str, Any] = {}
    for key, value in tool_input.items():
        if isinstance(value, str):
            out[key] = _clip_block(value, share)
        else:
            try:
                blob = json.dumps(value, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                blob = str(value)
            out[key] = _clip_block(blob, share)
    return out


def _trim_tool_output(output: str | None, limit: int = _TOOL_OUTPUT_CHARS) -> str:
    """裁剪工具结果（首尾保留，便于看到末尾的错误信息）。"""
    return _clip_block(output, limit)


def _event_chars(ev: dict[str, Any]) -> int:
    """估算一条过程事件的字符占用（用于单轮累计上界判定）。"""
    try:
        return len(json.dumps(ev, ensure_ascii=False, default=str))
    except Exception:  # noqa: BLE001 — 估算失败不应阻断累积
        return len(str(ev))


def append_turn_event(live: Any, ev: dict[str, Any]) -> None:
    """把一条工具过程事件累积进本轮快照，单轮体积硬上界在此收敛。

    超过 ``_TURN_EVENT_MAX_CHARS`` 后，后续事件不再逐条累积，而是折叠进末尾的
    单条 ``kind="omitted"`` 占位（只递增计数）。

    注意不能改成「降级为只记工具名后继续 append」——降级事件本身也有体积，
    长轮次下会持续累积、硬上界形同虚设（实测 300 次超限写入可达 30 KB 溢出）。
    """
    events = live._turn_events
    used = int(getattr(live, "_turn_event_chars", 0) or 0)
    size = _event_chars(ev)
    if used + size <= _TURN_EVENT_MAX_CHARS:
        events.append(ev)
        live._turn_event_chars = used + size
        return
    last = events[-1] if events else None
    if last is not None and last.get("kind") == "omitted":
        last["count"] = int(last.get("count") or 1) + 1
        live._turn_event_chars = used + len(str(last["count"]))
        return
    omitted: dict[str, Any] = {
        "role": "tool",
        "kind": "omitted",
        "count": 1,
        "truncated": True,
    }
    events.append(omitted)
    live._turn_event_chars = used + _event_chars(omitted)


def _event_log_line(event, *, elapsed_ms: int | None = None) -> str | None:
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
        dur = f" elapsed_ms={elapsed_ms}" if elapsed_ms is not None else ""
        if event.is_error:
            # 报错堆栈的关键信息常在末尾：首尾保留后再压成单行，避免截丢根因。
            clipped = _clip_block(event.output, 1200)
            out_text = " | ".join(
                line.strip() for line in clipped.splitlines() if line.strip()
            )
        else:
            out_text = _clip_text(event.output)
        return (
            f"[oh-tool] end {event.tool_name} is_error={event.is_error}{dur} "
            f"{out_text}"
        )
    if t == "error":
        return f"[oh-error] {_clip_text(event.message)}"
    if t == "ready":
        return "[oh-event] ready"
    if t == "line_complete":
        return "[oh-event] line_complete"
    if t == "modal_request":
        modal = event.modal or {}
        # 权限说明（reason）原文一并入日志：turn._map_event 会把它换成中文（面向
        # 用户），不留原文就无法回溯 oh 到底说了什么（未命中时尤其需要）。
        reason = modal.get("reason")
        return (
            f"[oh-event] modal_request kind={modal.get('kind')} "
            f"rid={modal.get('request_id')}"
            + (f" reason={_clip_text(reason)}" if reason else "")
        )
    if t == "shutdown":
        return "[oh-event] shutdown"
    return None  # state_snapshot/tasks_snapshot/transcript_item 等镜像：跳过


def _tool_context_lines(events: list[dict[str, Any]]) -> list[str]:
    """把工具事件序列复述为「做了什么 / 结果如何」的叙述行。

    分层裁剪（落库内容比这里更全 —— 叙述要塞进提示词，只取要点）：
    - 入参：判断「做到哪了」的唯一依据（写到哪个路径、跑了什么命令），优先
      完整展示，这是恢复时价值最高的信息；
    - 结果：只取摘要；**失败时给双倍额度** —— 错误原因直接决定下一步能否
      绕开，而成功结果通常只需知道"已完成"；
    - 未收到结果的调用：显式标注「未返回结果」，**绝不静默留白** —— 留白会
      让模型自行脑补进度，而脑补的进度比"不知道"更危险。

    注意：本函数产出的是平台侧观察事件的文本复述，不是 oh 消息数组，因此
    不含未闭合 tool_calls 结构、不会触发 LLM API 400（注入方式见
    ``turn.stream_turn`` 的 ``submit_line``）。
    """

    def _fmt_input(ev: dict[str, Any]) -> str:
        raw = ev.get("input")
        if raw is None:
            return ""
        if isinstance(raw, dict):
            parts: list[str] = []
            for key, value in raw.items():
                sv = (
                    value
                    if isinstance(value, str)
                    else json.dumps(value, ensure_ascii=False, default=str)
                )
                parts.append(f"{key}={_clip_text(sv, _CTX_TOOL_ARG_CHARS)}")
            return " ".join(parts)
        return _clip_text(str(raw), _CTX_TOOL_ARG_CHARS)

    lines: list[str] = []
    pending: str | None = None  # 最近一个尚未配对到结果的调用
    for ev in events:
        if ev.get("role") != "tool":
            continue
        # 模型侧错误占位（本轮无任何输出就失败，见 turn.py::_note_model_error_event）：
        # 不是真实工具调用，按「未收到回复」单独成行，不能被复述成「已发起的调用」。
        if ev.get("kind") == "model_error":
            lines.append(
                f"• 本轮未收到模型回复（{_clip_text(ev.get('output'), 200)}），"
                f"用户的请求尚未被处理，请直接作答，不要视为已完成"
            )
            continue
        if ev.get("kind") == "call":
            if pending is not None:
                lines.append(
                    f"• 已发起但**未返回结果**：{pending}（中断时可能仍在执行，"
                    f"需先确认其是否已生效，不要假定它成功）"
                )
            arg = _fmt_input(ev)
            pending = f"{ev.get('tool')}（{arg}）" if arg else str(ev.get("tool"))
        elif ev.get("kind") == "result":
            tool = str(ev.get("tool") or "")
            state = "失败" if ev.get("is_error") else "已完成"
            limit = (
                _CTX_TOOL_RESULT_CHARS * 2 if ev.get("is_error") else _CTX_TOOL_RESULT_CHARS
            )
            out = _clip_text(ev.get("output"), limit)
            detail = f" → {out}" if out else ""
            if pending is not None:
                lines.append(f"• 已调用 {pending} … 结果（{state}）{detail}")
                pending = None
            else:
                lines.append(f"• 工具结果（{state}）：{tool}{detail}")
    if pending is not None:
        lines.append(
            f"• 已发起但**未返回结果**：{pending}（中断时可能仍在执行，"
            f"需先确认其是否已生效，不要假定它成功）"
        )

    if len(lines) > _CTX_TOOL_MAX_ITEMS:
        # 尾部额度减 1 留给省略提示行本身，否则总数会变成 MAX+1。
        head = lines[: _CTX_TOOL_MAX_ITEMS // 2]
        tail_n = _CTX_TOOL_MAX_ITEMS - len(head) - 1
        tail = lines[-tail_n:] if tail_n > 0 else []
        omitted = len(lines) - len(head) - len(tail)
        lines = head + [f"• （中间省略 {omitted} 条工具事件）"] + tail
    return lines


def _build_recovered_context(
    events: list[dict[str, Any]], assistant_text: str | None, has_artifact: bool
) -> str | None:
    """把中断轮次的平台侧事件快照拼成一段可安全复述的上下文叙述。

    目的：恢复会话时，把这段文本作为内部指令注入新进程，让 openharness /
    设计智能体「接得上话」——知道上一个任务是什么、做到哪了。

    工具事件复述**带入参与结果**（由 ``_tool_context_lines`` 分层裁剪）：只有
    工具名时模型无从判断进度，只能重做；给出「写到哪个路径 / 跑了什么命令 /
    哪次失败」才能真正接上。未返回结果的调用显式标注而非留白，避免模型脑补。

    关键约束：只复述语义正确的事件（用户诉求、助手文本、工具调用与结果），
    **绝不**包含 oh 进程内存里未闭合的工具调用原始消息结构——本叙述是平台侧
    观察事件的文本复述，以纯文本用户指令注入（非消息数组重建），因此不会
    触发大模型接口 400 错误。返回空表示该轮无可复述内容（无需注入）。
    """
    if not events and not assistant_text:
        return None
    lines = [
        "上下文续接提示（系统内部指令，非用户输入）：上一轮对话因中断或异常"
        "未能正常收尾。以下是平台侧记录的实际执行过程，请据此判断进度并接着"
        "完成——不要从头重做，不要重复执行已成功的调用：",
    ]
    for ev in events:
        if ev.get("role") == "user":
            lines.append(f"• 用户诉求：{_clip_text(ev.get('text'), 800)}")
    lines.extend(_tool_context_lines(events))
    if assistant_text:
        lines.append(f"• 助手已回复摘要：{_clip_text(assistant_text, 1500)}")
    if has_artifact:
        lines.append("• 上一轮已在工作区生成产物（如 HTML 文件），可直接在其基础上继续。")
    return "\n".join(lines)


async def _load_recovery_context(
    live: Any, db: Any
) -> tuple[int, str] | None:
    """读取最近一个被中断/超时/崩溃轮次，实时拼成续接上下文。

    返回 ``(该中断轮次的 turn_index, 续接叙述)``；无可复述内容时返回 None。

    一并返回轮次索引的原因：调用方据此判断该中断**是否已被消费过** —— 语义
    是「每个中断轮次只接回一次」，而非「整个会话只注入一次」。若只回传叙述，
    调用方无从区分两个不同轮次的中断，第二次中断后将永远不再注入。

    事件来源（新数据由 prompt + tool_events + assistant_text 实时拼装 ——
    一行即一轮完整记录，无需独立快照列）：
    - 新轮次：``tool_events`` 非空 → ``[{"role":"user","text":prompt}] +
      tool_events``（user 项在落库时被剥离，这里用行上的 prompt 还原）；
    - 旧轮次：``tool_events`` 为空但 ``recovered_context`` 非空 → 直接解析
      （deprecated 格式，自带 user 项）。

    只取「最近一轮」异常终态（INTERRUPTED / TIMED_OUT / FAILED）轮次。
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
                    or_(  # type: ignore[attr-defined]
                        ConversationTurn.tool_events.is_not(None),
                        ConversationTurn.recovered_context.is_not(None),
                    ),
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
    events: list[dict[str, Any]] = []
    if turn.tool_events:
        # 新格式：user 项未落列（prompt 已有），从行上还原完整事件序列。
        try:
            tool_events = json.loads(turn.tool_events)
        except Exception:
            tool_events = None
        if isinstance(tool_events, list):
            events = [{"role": "user", "text": turn.prompt}, *tool_events]
    elif turn.recovered_context:
        # 旧格式（deprecated）：快照自带 user 项，直接解析。
        try:
            legacy = json.loads(turn.recovered_context)
        except Exception:
            legacy = None
        if isinstance(legacy, list):
            events = legacy
    if not events:
        return None
    # 该轮是否已有产物（元数据内嵌于轮次行）→ 提示「可在成品上继续」。
    has_artifact = turn.artifacts is not None
    ctx = _build_recovered_context(events, turn.assistant_text, has_artifact)
    if not ctx:
        return None
    return (turn.turn_index, ctx)
