"""会话对话轮次主流程（TurnMixin）。

涵盖：WS 握手就绪泵、模型切换、对话主流程 stream_turn（含 oh 协议事件
映射 / 中断处理 / 审批弹窗）、中断轮次定格（recovered_context 落库）与
轮次终态化。

作为 mixin 由 SessionSupervisor 组合；方法体内通过 self.xxx 调用其他
mixin / 门面方法，运行时全部解析到组合后的 SessionSupervisor 实例。
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)
from datetime import datetime, timezone
from typing import Any, AsyncGenerator, Literal

from sqlalchemy import update

from app.config import settings
from app.core.adapter import ProtocolAdapter
from app.core.image_compact import compact_image_file
from app.core.protocol import BackendEvent
from app.db.models import (
    Conversation,
    ConversationTurn,
    SessionStatus,
    TurnStatus,
)
from app.observability.metrics import SESSIONS_LIVE, track_turn
from app.session.errors import BackendCrashed, SessionBusy, SessionNotFound
from app.session.lifecycle import (
    IllegalTransition,
    SessionState,
    transition,
)
from app.session import logs as log_stream
from app.session.recovery_context import (
    _DELTA_LOG_CHARS,
    _clip_text,
    _event_log_line,
    _load_recovery_context,
    _trim_tool_input,
    _trim_tool_output,
    append_turn_event,
)


@dataclass(frozen=True)
class FinalizeTurnResult:
    """轮次终态化结果。

    ``has_artifact`` 保持旧调用方可用的语义；``status`` / ``rowcount`` 暴露
    CAS 实际胜出的终态，供事件泵生成与 DB 一致的终态帧。
    """

    has_artifact: bool
    status: TurnStatus
    rowcount: int


def decide_interrupted_finalize_action(
    in_memory_status: TurnStatus | None,
    db_status: TurnStatus,
    memory_finished_at: datetime | None,
) -> Literal["skip", "reconcile", "overwrite"]:
    """决定中断收尾对 DB 行的动作；最终竞态结果仍由 CAS rowcount 决定。

    - DB 已终态：跳过，绝不把 COMPLETED/FAILED 伪造成 INTERRUPTED。
    - DB 仍 RUNNING、内存仍 RUNNING：按用户中断意图覆盖为 INTERRUPTED。
    - DB 仍 RUNNING、内存已终态：回写内存终态，避免 commit 失败后卡 RUNNING。
    """
    if db_status is not TurnStatus.RUNNING:
        return "skip"
    if in_memory_status is TurnStatus.RUNNING or in_memory_status is None:
        return "overwrite"
    if in_memory_status in (
        TurnStatus.COMPLETED,
        TurnStatus.FAILED,
        TurnStatus.INTERRUPTED,
        TurnStatus.TIMED_OUT,
    ):
        return "reconcile"
    return "skip"


# ── oh 透传错误消息中文化 ──────────────────────────────────────────────
# error 事件的 message 来自 oh 进程（英文原文），无法穷举翻译：已知高频文案做特征
# 映射，未命中**也不原样透传英文**（见 _oh_error_zh）—— 界面只出中文，原始英文与
# 状态码由 [oh-error] 落会话日志。
# 这里原有一张 _OH_ERROR_ZH 精确匹配字典（"API error" → 中文）：oh 实际发的是
# "API error: {异常原文}"，整串精确匹配永不命中，属死代码，已并入 _OH_ERROR_PATTERNS。

# 「模型没吐字」类错误（空回复 + 同类模型侧异常）面向用户的一句话提示。
# oh 的空回复原文是 "Model returned an empty assistant message. The turn
# was ignored to keep the session healthy." —— 精确匹配命中不了（原文带后
# 半句），故登记进 _OH_ERROR_PATTERNS 做特征匹配。
EMPTY_REPLY_LABEL = "模型未返回内容（空回复）"
# 非空回复、但同样「模型没吐出任何内容」的兜底异常（oh 轮次内意外异常、流结束
# 却无最终消息）与空回复共用同一条自动催答链路，见 _RETRIABLE_MODEL_ERRORS。
MODEL_ERROR_LABEL = "模型异常"
# oh catch-all 错误的完整中文句（同时是 _OH_ERROR_PATTERNS 与催答判据的唯一
# 来源）。催答判据故意用**整句**而不是「模型异常」四个连续字：后者太短，会让
# 任何带这四字的终态/兜底文案（如「模型异常，已自动重试 2 次…」「模型异常，请
# 稍后重试或切换其它模型」）被误扫成可催答。
_OH_UNEXPECTED_BACKEND_ERROR_ZH = (
    f"{MODEL_ERROR_LABEL}，请重新发送或尝试切换其它可用模型"
)

# 「模型没吐字」自动催答（settings.empty_reply_retry_limit）：oh 只丢弃了空的 assistant
# 消息，本轮用户诉求仍在进程内存里，故一句短提示就能让模型在原上下文上重答。
# 措辞明说「不是新问题」，避免模型把它当成新诉求重做一遍。
EMPTY_REPLY_NUDGE = (
    "【系统提示，非用户输入】你上一条回复返回为空，用户未收到任何内容。"
    "请针对上面刚刚那条用户请求，在当前上下文基础上重新完整作答一次；"
    "不要把它当作新问题，不要重复已完成的工具调用，直接给出回复。"
)

# 中断后进程重建（--resume）失败的引导文案。首次给「重连重试」（oh --resume
# 偶发失败靠重连即可恢复，不轻易丢弃用户想保留的上下文）；连续失败达
# settings.resume_failure_limit 后升级为明确引导开新会话（快照多半已损坏，
# 继续重试只会死循环；历史与产物仍保留）。RESUME_EXHAUSTED_MSG 兼作短路
# 后重复提交的回执。
RESUME_RETRY_HINT = "刷新页面重连后重试；若反复失败请开启新会话"
RESUME_EXHAUSTED_MSG = (
    "会话上下文多次重建失败，快照可能已损坏，请开启新会话继续"
    "（本会话的历史与已生成产物仍会保留）。"
)

# 面向用户的中文文案常量（错误与权限说明共用一套匹配口径）。
# 上下文超长：OpenAI 兼容网关有两种措辞，归为一句「开新会话」—— 原地重发只会
# 再撞一次同样的上限。
_CONTEXT_OVERFLOW_ZH = "对话内容已超出模型上下文上限，请开启新会话继续"
_RATE_LIMIT_ZH = "模型调用过于频繁（429），请稍后重试或切换其它模型"
_OVERLOADED_ZH = "模型服务当前过载，请稍后重试或切换其它模型"
# 密钥/鉴权类：与其余鉴权文案统一给「切换模型」建议（平台上确实只能靠切模恢复）。
_BAD_KEY_ZH = "模型鉴权失败，请尝试切换其它可用模型"

# 上游/网关错误特征串 → 面向用户的**一句话**提示。判据取自真实网关响应：模型名
# 不存在时返回 404 model_not_found，403 AccessDenied.Unpurchased 则是「模型名有效
# 但该密钥未开通」。
# 顺序即优先级：**具体语义串 > 显式状态码串 > 通用串**。同一句原文常同时含多个
# 特征（如 "API error: Error code: 400 - {...maximum context length...}"），排在
# 前面的赢 —— 挪动顺序等于改行为，必须与测试里的「遮蔽回归」用例一起改。
_OH_ERROR_PATTERNS: tuple[tuple[str, str], ...] = (
    # 1-2：两类「模型没吐字」，必须留在最前 —— 催答分类判据依赖原文先命中（
    # 自动催答见 _RETRIABLE_MODEL_ERRORS；两条的中文均与 MODEL_ERROR_LABEL 同词表）。
    ("empty assistant message", EMPTY_REPLY_LABEL),
    ("Unexpected backend error", _OH_UNEXPECTED_BACKEND_ERROR_ZH),
    # 3-5：模型可用性类，比通用状态码更具体
    ("AccessDenied.Unpurchased", "模型未开通（403），请尝试切换其它可用模型"),
    ("Access to model denied", "模型无访问权限，请尝试切换其它可用模型"),
    ("model_not_found", "模型不存在，请尝试切换其它可用模型"),
    # 6-10：容量与流量类
    ("maximum context length", _CONTEXT_OVERFLOW_ZH),
    ("context_length_exceeded", _CONTEXT_OVERFLOW_ZH),
    ("rate limit", _RATE_LIMIT_ZH),
    ("too many requests", _RATE_LIMIT_ZH),
    ("overloaded", _OVERLOADED_ZH),
    # 11-12：密钥类，排在通用 401 之前（401 原文常与 Incorrect API key 同现）
    ("invalid api key", _BAD_KEY_ZH),
    ("incorrect api key", _BAD_KEY_ZH),
    # 13-15：显式状态码（保留码号便于排查）
    ("Error code: 401", "模型鉴权失败（401），请尝试切换其它可用模型"),
    ("Error code: 403", "模型访问被拒绝（403），请尝试切换其它可用模型"),
    ("Network error:", "模型响应失败，请尝试切换其它可用模型"),
    # 16：没带码的鉴权串（显式状态码已在上面）
    ("unauthorized", _BAD_KEY_ZH),
    # 注意：**不登记** oh 的统一外壳 "API error"。它是所有上游调用错误的前缀，
    # 一旦入表就会抢在 HTTP 码兜底之前命中（_oh_error_zh 是先匹表、后取码），
    # 使 5xx/4xx 丢掉码号线索。未命中的 "API error: ..." 自然落到带码兜底。
)

# 只认这两种显式形态，并排除后接更多数字的情况（"Error code: 1000 tokens" 不是
# 状态码），避开把 token 数/行数/端口等三位以上数字当状态码。
_STATUS_CODE_RE = re.compile(
    r"(?:error code|status[_ ]code)[\s:=]+(\d{3})(?!\d)", re.IGNORECASE
)

# oh 权限引擎（OpenHarness permissions/checker.py）的说明文字是英文，会随
# approval_request 帧原样进审批卡片（前端只渲染、不翻译）—— 这里按特征串映射成
# 「为什么要确认 / 被什么规则挡住」。allowed=True 的说明（read-only / auto mode）
# 不进审批卡片，故不登记。
_OH_PERMISSION_REASON_ZH: tuple[tuple[str, str], ...] = (
    ("sensitive credential path", "该路径属于敏感凭据文件，平台已拒绝访问"),
    ("is explicitly denied", "该工具已被禁用，需要管理员放开配置"),
    ("matches deny rule", "该操作命中了禁止规则，已拒绝"),
    ("matches deny pattern", "该操作命中了禁止规则，已拒绝"),
    ("plan mode blocks mutating tools", "规划模式下不允许修改文件，退出规划模式后可继续"),
    # 措辞跟 UI 标签对齐：default 模式在下拉里叫「交互审批」（PolicySelector 的
    # label），说「默认模式」用户在界面上找不到对应项。oh 还会在本条原文尾部追加
    # bash 提示，不单独翻译，随 [oh-event] 日志留原文。
    (
        "mutating tools require user confirmation",
        "交互审批模式下修改类操作需要你确认；点「允许一次」继续，或切到「全自动」免确认",
    ),
)
_PERMISSION_REASON_FALLBACK_ZH = "该操作需要你确认后才会执行"


def _match_marker_zh(
    text: str | None, table: tuple[tuple[str, str], ...]
) -> str | None:
    """按表内顺序做大小写无关的子串匹配，返回首个命中的中文（未命中返回 None）。

    错误文案表与权限说明表共用：oh 原文首字母大写、登记串全小写，两张表各自
    写匹配逻辑迟早有人漏掉小写化，统一到一处。
    """
    if not text:
        return None
    lowered = text.strip().lower()
    for marker, zh in table:
        if marker.lower() in lowered:
            return zh
    return None


def _extract_status_code(text: str | None) -> int | None:
    """从上游英文错误原文里取显式 HTTP 状态码，只认 4xx/5xx。"""
    if not text:
        return None
    match = _STATUS_CODE_RE.search(text)
    if not match:
        return None
    code = int(match.group(1))
    return code if 400 <= code < 600 else None


def _oh_error_zh(message: str | None) -> str | None:
    """把 oh error 事件的英文原文映射为中文一句话。

    未命中特征表时**不再原样透传英文**（那是界面出现整段英文的根因）：能取到
    状态码就带码，取不到给一句通用中文。原始英文仍由 [oh-error] 落会话日志
    （按 _EVENT_LOG_CHARS 截断），排查线索不丢。
    """
    if not message:
        return message
    known = _match_marker_zh(message, _OH_ERROR_PATTERNS)
    if known:
        return known
    code = _extract_status_code(message)
    if code is not None:
        return f"模型接口调用失败（HTTP {code}），请稍后重试或切换其它模型"
    # 兜底句刻意用「模型响应异常」而不是「模型异常」四个连续字 —— 后者是
    # _RETRIABLE_MODEL_ERRORS 的催答判据，撞进去会让 404/网络/协议类不可重试的
    # 错误被误判成可催答，用户白等一整轮预算（见该表上方警示）。
    return "模型响应异常，请稍后重试或切换其它模型"


def _oh_permission_reason_zh(reason: str | None) -> tuple[str | None, bool]:
    """把权限说明映射为中文，返回 (文案, 是否命中特征)。

    未命中给一句通用中文：审批卡片对用户只出中文，原文由调用方告警与 [oh-event]
    日志留存。question 类文案由模型自产，不经本函数。
    """
    if not reason or not reason.strip():
        return reason, False
    hit = _match_marker_zh(reason, _OH_PERMISSION_REASON_ZH)
    if hit:
        return hit, True
    return _PERMISSION_REASON_FALLBACK_ZH, False


# 可自动催答的 error 事件特征 → 催答类别（oh 英文原文与本模块已翻译中文双登记：
# 催答重试时拿到的可能是上一轮已翻译过的文本）。
# 刻意**不**登记 401 / 403 / 模型未开通 / 模型不存在 / 网络类 —— 那些重试必然
# 同样失败，只会让用户白等一整轮催答预算。
# 后两条（stream finished without a final message / Unexpected backend error）在
# 当前部署镜像的 oh 构建里不会以 error 事件浮出（backend_host::_run_active_request
# 只有 except CancelledError，异常直接逃逸成进程退出），属跨 oh 版本的防御性登记；
# 空回复是唯一确定会走这条链路的错误。
_RETRIABLE_MODEL_ERRORS: tuple[tuple[str, str], ...] = (
    ("empty assistant message", "empty_reply"),
    (EMPTY_REPLY_LABEL, "empty_reply"),
    ("Model stream finished without a final message", "model_error"),
    ("Unexpected backend error", "model_error"),
    # 已翻译文本的判据用**完整句**（而非「模型异常」四字）：否则任何含这四字
    # 的终态/兜底文案都会被误判成可催答。改 _OH_UNEXPECTED_BACKEND_ERROR_ZH 时
    # 本条自动跟随（两者引用同一常量）。
    (_OH_UNEXPECTED_BACKEND_ERROR_ZH, "model_error"),
)


def _retriable_model_error_kind(message: str | None) -> str | None:
    """判定 oh error 事件是否属于可自动催答的「模型没吐字」类。

    返回 ``"empty_reply"`` / ``"model_error"`` 或 None（不可催答）。匹配大小写
    无关，中文原样比对。
    """
    if not message:
        return None
    text = message.strip().lower()
    for marker, kind in _RETRIABLE_MODEL_ERRORS:
        if marker.lower() in text:
            return kind
    return None


def _retrying_message(kind: str, attempt: int, limit: int) -> str:
    """催答进行中的消息流提示：让用户知道没卡死、以及这是第几次重试。

    limit 由调用方传 settings.empty_reply_retry_limit 的**运行时值**，避免运维
    经 compose 覆盖额度后界面计数与真实上限不一致。
    """
    label = EMPTY_REPLY_LABEL if kind == "empty_reply" else MODEL_ERROR_LABEL
    return f"{label}，正在重试（第 {attempt}/{limit} 次）…"


def _retry_exhausted_hint(attempt: int) -> str:
    """催答额度用尽后的终态文案：明说已经自动重试过几次。

    与「一次都没重试」的兜底句（「模型响应异常…」）拉开差别，避免用户无法
    判断平台到底做过什么。技术原文（含状态码）仍由 [oh-error] 落会话日志。
    """
    return (
        f"{MODEL_ERROR_LABEL}，已自动重试 {attempt} 次仍未响应，请稍后重试"
    )


def _is_empty_reply(message: str | None) -> bool:
    """判定 oh error 事件是否为「模型空回复」（自动催答的主触发条件）。

    兼容原始英文与已经过 _oh_error_zh 翻译的中文（催答重试时拿到的可能是
    上一轮已翻译过的文本）。
    """
    return _retriable_model_error_kind(message) == "empty_reply"


_MODEL_CMD = "/model"

# 斜杠命令回显排空上限（秒）。oh 的 backend_host 对**每次** handle_line（含
# /model、/permissions set 这类命令）都会补发 命令回显 + status/tasks 快照 +
# line_complete（OpenHarness/src/openharness/ui/backend_host.py::_process_line 末尾）。
# 命令处理若在这些帧入队前就返回，残留帧会被紧随其后的用户文本轮次消费 ——
# 详见 _drain_command_echo。正常回显毫秒级到达，此处仅作兜底上限。
_COMMAND_ECHO_TIMEOUT_SECONDS = 15.0


def _is_model_command(text: str) -> bool:
    """严格判定 ``/model`` 切换命令：仅 ``/model`` 本身或 ``/model <name>``。

    必须与前端 ``isModelSwitchCommand``（frontend/src/utils/model.ts）同规则。
    宽松的 ``startswith("/model")`` 会把 ``/models`` / ``/model1`` 这类普通输入
    误判为命令：前端按普通消息处理（addUserMessage 置 turnActive）并乐观回显，
    后端却拦截为命令且不产出任何轮次终态帧（turn_complete/turn_error）——
    ``turnActive`` 因此永久卡在 true，输入区一直显示「轮次执行中」，
    用户只能刷新页面恢复。
    """
    stripped = text.lstrip()
    return stripped == _MODEL_CMD or stripped.startswith(_MODEL_CMD + " ")


def _discard_pending_events(live: LiveSession) -> int:
    """丢弃适配器事件队列里已到达的残留帧，返回丢弃条数。

    残留的 EOF 哨兵 ``None`` 会让下一次提交被当成「后端进程意外退出」直接判失败，
    残留的 delta 会污染下一次提交的回答（输出串轮）。

    注意：这只适用于**确认没有 pending 行**的场景（提交前清理、teardown/crash
    收尾）。如果 ``live._line_pending`` 为真，队列里的 ``line_complete`` 属于
    待收尾的行，盲扫会把唯一的边界哨兵丢掉（见 _await_line_complete）。
    """
    events = getattr(live.adapter, "events", None)
    if events is None:
        return 0
    dropped = 0
    while True:
        try:
            events.get_nowait()
        except asyncio.QueueEmpty:
            break
        dropped += 1
    return dropped

_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

class TurnHandler:
        def _build_images(self, image_paths: list[str]) -> list[dict]:
            """把图片路径列表读成 oh FrontendImageAttachment 列表。

            每个元素形如 {"media_type": "...", "data": "<纯 base64>", "source_path": "..."}。
            data 是纯 base64（不含 data: 前缀），oh 的 openai_client 会自行拼前缀。
            未知格式 / 文件不存在的路径直接跳过，不阻塞主流程。

            送进模型的那一份先过大图压缩（见 core/image_compact）：原图 3MB
            编码后 4MB，四张就 16MB 且随历史每轮重发，上游只会回「模型异常」，
            而 compact 按固定 token 估算不会兜底。source_path 仍指向**原图**，
            模型需要看清细节时可自行读取，用户上传的文件也不被改写。
            """
            out = []
            for p in image_paths:
                path = Path(p)
                media_type = _MIME_BY_EXT.get(path.suffix.lower())
                if media_type is None or not path.is_file():
                    continue
                compacted = compact_image_file(path)
                if compacted is not None:
                    payload, note = compacted
                    media_type = "image/jpeg"
                    log.info(
                        "图片进模型前已压缩 name=%s %dKB -> %dKB (%s)",
                        path.name, path.stat().st_size // 1024, len(payload) // 1024, note,
                    )
                else:
                    payload = path.read_bytes()
                out.append({
                    "media_type": media_type,
                    "data": base64.b64encode(payload).decode("ascii"),
                    "source_path": str(path),
                })
            return out

        async def _submit_oh_line(
            self, live: LiveSession, text: str, *, kind: str, track: bool = True,
            images: list[dict] | None = None,
        ) -> None:
            """向 oh 提交一行；track=True 时登记 line 状态。

            用户文本/催答必须 track=True；内部命令（/permissions、/model、恢复
            上下文）由各自的 drain 逻辑消费 line_complete，track=False，避免
            与用户轮次的行状态互相覆盖。
            """
            adapter = live.adapter
            if adapter is None:
                raise SessionNotFound(live.sid)
            if track:
                live._line_seq += 1
                live._line_pending = True
                live._line_kind = kind
                live._line_started_at = time.monotonic()
            try:
                await adapter.submit_line(text, images=images)
            except BaseException:
                if track:
                    live._line_pending = False
                    live._line_kind = None
                raise

        async def _await_line_complete(
            self, live: LiveSession, deadline: float, *, reason: str
        ) -> Literal["complete", "eof", "tearing_down", "timeout"]:
            """排空当前行的尾部事件，直到 line_complete；不 finalize 本轮。

            空回复 error 之后，oh 还会补发 status_snapshot / tasks_snapshot /
            line_complete。必须先消费掉这条 line_complete，再提交催答；否则它
            会被当前轮次当作“本轮完成”（方案 P0-A）。
            """
            loop = asyncio.get_running_loop()
            while True:
                if live._tearing_down:
                    return "tearing_down"
                adapter = live.adapter
                if adapter is None:
                    return "tearing_down" if live._tearing_down else "eof"
                remaining = deadline - loop.time()
                if remaining <= 0:
                    await log_stream.log_event(
                        str(live.sid), "warning",
                        f"[turn] 等待 line_complete 超时（{reason}）",
                    )
                    return "timeout"
                try:
                    event = await asyncio.wait_for(
                        adapter.events.get(), timeout=max(0.1, remaining)
                    )
                except asyncio.TimeoutError:
                    await log_stream.log_event(
                        str(live.sid), "warning",
                        f"[turn] 等待 line_complete 超时（{reason}）",
                    )
                    return "timeout"
                if live._tearing_down:
                    return "tearing_down"
                if event is None:
                    return "tearing_down" if live._tearing_down else "eof"
                if event.type == "line_complete":
                    if not live._line_pending:
                        live._stale_line_completes += 1
                    live._line_pending = False
                    live._line_kind = None
                    await log_stream.log_event(
                        str(live.sid), "info",
                        f"[turn] 行已收尾（{reason} line_seq={live._line_seq}）",
                    )
                    return "complete"
                if event.type == "assistant_delta":
                    live._assistant_buf.append(event.message or "")
                    continue
                if event.type == "assistant_complete":
                    live._assistant_buf = [event.message or ""]
                    continue
                if event.type == "tool_started":
                    append_turn_event(
                        live,
                        {
                            "role": "tool",
                            "kind": "call",
                            "tool": event.tool_name,
                            "input": _trim_tool_input(event.tool_input),
                        },
                    )
                elif event.type == "tool_completed":
                    append_turn_event(
                        live,
                        {
                            "role": "tool",
                            "kind": "result",
                            "tool": event.tool_name,
                            "is_error": bool(event.is_error),
                            "output": _trim_tool_output(event.output),
                        },
                    )
                summary = _event_log_line(event)
                if summary:
                    await log_stream.log_event(str(live.sid), "info", summary)

        async def pump_ready(self, sid: uuid.UUID | str) -> AsyncGenerator[dict[str, Any], None]:
            """WS 连接握手就绪泵：把 oh 的 ready 事件转发为 session_ready 帧。
    
            替代旧的 ``stream_turn(sid, "")`` 空文本泵 —— 不持久化轮次，
            因此不会产生空 prompt 的 phantom turn（RUNNING 卡死根因）。
            容器尚未挂载（spawn 进行中）时直接返回，由首个用户消息的
            stream_turn 就绪泵兜底。
            """
            live = self.get(sid)
            if live.busy:
                # 轮次执行中重连：会话确已就绪。发 session_ready 并在帧上标记
                # turn_active —— 前端据此结束「接入中」占位并**保持** turnActive
                # （停止按钮可点），而不是走 busy 分支被当作「提交被拒」复位
                # （否则重连会把正在跑的轮次误标为已结束、并弹误导性告警）。
                yield {"type": "session_ready", "turn_active": True}
                return
            if live.adapter is None:
                return
            if live.ready:
                yield {"type": "session_ready"}
                return
            loop = asyncio.get_running_loop()
            deadline = loop.time() + settings.turn_timeout_seconds
            err = await self._pump_until_ready(live, deadline)
            if err is not None:
                yield {"type": "turn_error", "message": err}
                return
            yield {"type": "session_ready"}
    
        async def _pump_until_ready(self, live: LiveSession, deadline: float) -> str | None:
            """泵事件直到收到 oh 的 ready 事件（容器就绪），不持久化任何轮次。
    
            返回 None 表示就绪；返回字符串为失败原因（超时 / 崩溃 / 后端错误）。
            调用方负责在就绪前不向 oh 写入内容。
            """
            loop = asyncio.get_running_loop()
            while not live.ready:
                if live._tearing_down:
                    return "会话已关闭"
                adapter = live.adapter
                if adapter is None:
                    return "会话已释放"
                timeout = max(0.1, deadline - loop.time())
                try:
                    event = await asyncio.wait_for(adapter.events.get(), timeout=timeout)
                except asyncio.TimeoutError:
                    return "容器启动超时，请重试"
                if event is None:
                    return "后端进程意外退出"
                if event.type == "ready":
                    live.ready = True
                    await self._warn_model_mismatch(live, event.state)
                    return None
                if event.type == "error":
                    return _oh_error_zh(event.message) or "后端启动失败"
                # ready 前的其他事件（delta/tool 等）不应出现；忽略并继续等待
            return None
    
        async def _warn_model_mismatch(
            self, live: LiveSession, state: dict[str, Any] | None
        ) -> None:
            """比对 oh 回报的 model 与会话请求的 ``--model``，不一致只记告警。

            背景：池容器把 settings.json 当网关唯一事实源，而 oh 取当前模型的优先级
            是「profile.last_model → profile.default_model」。容器复用等场景下，上一
            会话留下的脏 last_model 会静默压过本轮目标模型（同网关多模型时 URL/凭据
            相同、请求不报错，只能从计费与回答风格发现）。“界面选的模型 ==
            实际调用的模型”是产品不变式，此处把它变成可排查的日志：

              - 会话激活：ready / 启动事件爆发里的 state 快照；
              - 运行中切模：``/model`` 回显里的 state_snapshot（切换未落地时报警）。

            只告警不改显示、不打断轮次（不能因一个字段不一致而把正常会话推入失败）；
            未配 MODELS 注册表时跳过（那时 ``--model`` 可能是 alias，两边注定不等）。
            """
            if not settings.effective_models:
                return
            requested = self._current_model(live)
            reported = str((state or {}).get("model") or "").strip()
            if not requested or not reported:
                return
            if reported.lower() == requested.lower():
                return
            message = (
                f"模型不一致：会话请求 --model={requested}，oh 实际生效={reported}"
                "（容器 settings.json 的 profile.last_model 可能残留上一会话的模型）"
            )
            log.warning("%s (sid=%s)", message, live.sid)
            try:
                await log_stream.log_event(str(live.sid), "warn", message)
            except Exception:  # noqa: BLE001 — 告警不得影响轮次
                pass
    
        async def _drain_command_echo(self, live: LiveSession, deadline: float) -> bool:
            """排空斜杠命令自身的回显帧，直到该命令所在 turn 的 ``line_complete``。

            oh 的 backend_host 对**每次** handle_line（含 /model、/permissions set
            这类 slash 命令）都会补发命令回显 + status/tasks 快照 + line_complete
            （OpenHarness/src/openharness/ui/backend_host.py::_process_line 末尾）。
            命令处理若在这些帧入队前就返回，残留帧会被**紧随其后的用户文本轮次**
            消费：事件泵读到的第一条 line_complete 会立刻把那一轮判成已完成
            （turn_complete、零输出），真实的 assistant 事件（delta / tool /
            modal_request）全部滞留给再下一轮 —— 表现为「切完模型或权限后发消息
            秒完成、回答对不上问题、审批永不弹窗」。

            deadline 为排空上限（绝对 loop 时间）。返回 True 表示已看到
            line_complete（命令已收尾）；False 为超时或进程结束 —— 调用方自行
            决定是否致命（当前两处调用均只记日志，不阻塞用户轮次）。
            """
            loop = asyncio.get_running_loop()
            while True:
                if live._tearing_down:
                    return False
                adapter = live.adapter
                if adapter is None:
                    return False
                timeout = max(0.1, deadline - loop.time())
                try:
                    event = await asyncio.wait_for(
                        adapter.events.get(), timeout=timeout
                    )
                except asyncio.TimeoutError:
                    # 超时也丢弃已到达的残留帧（尚未到达的由轮次提交前再清一次）：
                    # 残留的 line_complete 会把下一条用户消息判成「秒完成、零输出」。
                    _discard_pending_events(live)
                    return False
                if event is None:
                    _discard_pending_events(live)
                    return False
                if event.type == "line_complete":
                    return True
                if event.type in ("ready", "state_snapshot"):
                    # 命令回显里带的模型快照是「切换是否真落地」的权威信号：
                    # /model 被 oh 拒（如模型不在 allowed_models）时，这里就会报不一致。
                    await self._warn_model_mismatch(live, event.state)

        async def _handle_model_switch(
            self, live: LiveSession, text: str, *, db: AsyncSession
        ) -> AsyncGenerator[dict[str, Any], None]:
            """处理 ``/model <name>`` 模型切换命令（前端通道②）。

            不启动 agent 轮次：校验模型注册表 → 重组 extra_args（--model +
            网关参数按新模型重算）→ 持久化 DB → 热重建 oh 进程（--resume
            恢复会话）→ 回执帧。重建失败时模型配置已保存，下次会话激活生效。

            互斥：切换涉及 teardown + rehydrate 重建进程，必须串行 ——
            两个 /model 并发执行时，后到者的 teardown 会杀掉前者的新进程
            （_await_ready 报 "startup interrupted by session teardown"）。
            切换期间置 busy，前端据此禁用切换入口（turnActive 置位）。
            """
            if live.busy:
                yield {"type": "busy"}
                return
            live._busy = True
            try:
                async for frame in self._model_switch_body(live, text, db=db):
                    yield frame
            finally:
                live._busy = False

        async def _model_switch_body(
            self, live: LiveSession, text: str, *, db: AsyncSession
        ) -> AsyncGenerator[dict[str, Any], None]:
            """/model 切换主体（互斥保护下执行，见 _handle_model_switch）。

            按「网关签名是否变化」分流（签名 = (base_url, api_key, api_format)）：

              1. 签名相同（同一网关下的兄弟模型）：容器 settings.json 里的网关与
                 凭据本来就是这一套，**不写文件**，只下发容器内 /model 让 oh 在
                 进程内换模型并重建 API 客户端（refresh_runtime_client）；
              2. 签名不同（跨网关）：先让容器按目标模型重写 settings.json / 凭据，
                 再下发 /model —— 同样不重建进程；
              3. 前两条都不可用：teardown + rehydrate（--resume）重建进程，会话
                 上下文由快照恢复（慢，兜底）。

            三条路径都不重启容器；切换前已把 --model 与新网关参数写入
            live.extra_args 与 DB，re-arm / rehydrate 均以 DB 为准。
            """
            name = text.lstrip()[len(_MODEL_CMD):].strip()
            if not name or any(ch.isspace() for ch in name):
                yield {"type": "system", "message": "/model 用法：/model <模型名>"}
                return
            live_st = getattr(live.session_type, "value", live.session_type)
            if settings.get_model(name, session_type=live_st) is None:
                known = ", ".join(
                    m.name for m in settings.models_for_session_type(live_st)
                ) or "（当前界面无可用模型）"
                yield {"type": "system", "message": f"当前界面不支持模型：{name}。可用模型：{known}"}
                return
            old_name = self._current_model(live)
            if name == old_name:
                # 无变化同样静默（用户无感）：仅回投确认帧校正前端下拉显示态。
                yield {"type": "model_switched", "model": name}
                return
            # 重组 extra_args：剥掉 --model 与旧网关参数，替换后按新模型重算网关。
            args = list(live.extra_args or [])
            new_args: list[str] = []
            i = 0
            while i < len(args):
                if args[i] in ("--model", "--base-url", "--api-key", "--api-format"):
                    i += 2
                    continue
                new_args.append(args[i])
                i += 1
            new_args = self._apply_model_gateway(
                [*new_args, "--model", name], session_type=live_st
            )
            live.extra_args = new_args
            # 持久化 DB（rehydrate / re-arm 重建时以 DB 为准）。
            try:
                conv = await db.get(Conversation, live.sid)
                if conv is not None:
                    conv.extra_args = json.dumps(new_args)
                    await db.commit()
            except Exception as exc:
                log.warning("模型切换持久化失败 (sid=%s): %s", live.sid, exc)
            # ── 分流：网关签名（base_url/api_key/api_format）不变时不动容器配置 ──
            # 同网关的兄弟模型共用同一套网关与凭据（会话激活时已写入全量
            # allowed_models），故无需重写 settings.json，直接下发 /model 让 oh 在
            # 进程内换模型并重建 API 客户端。文件里的模型名即使短暂滞后也不影响运行：
            # 任何一次 spawn（re-arm / rehydrate）都会按 DB 的 --model 重写配置文件。
            same_gateway = (
                bool(old_name)
                and self._gateway_args(old_name) is not None
                and self._gateway_args(old_name) == self._gateway_args(name)
            )
            if same_gateway:
                try:
                    if live.adapter is None or not live.ready:
                        raise RuntimeError("会话后端未就绪")
                    await self._submit_oh_line(
                        live, f"/model {name}", kind="command", track=False
                    )
                    # 必须排空命令自身的回显（见 _drain_command_echo）：否则残留的
                    # line_complete 会被下一条用户消息的轮次消费，把那一轮判成
                    # 「秒完成、零输出」，真实回答串到再下一轮。
                    loop = asyncio.get_running_loop()
                    drained = await self._drain_command_echo(
                        live, loop.time() + _COMMAND_ECHO_TIMEOUT_SECONDS
                    )
                    log.info(
                        "模型热切成功（同网关，未重写配置）(sid=%s): %s → %s%s",
                        live.sid, old_name, name,
                        "" if drained else "（命令回显排空超时，可能存在残留帧）",
                    )
                    await log_stream.log_event(
                        str(live.sid), "info",
                        f"[model] switched {old_name} -> {name} "
                        f"(path=same_gateway, drained={drained})",
                    )
                    # 不重建进程：仅回投静默确认帧校正下拉显示态。
                    yield {"type": "model_switched", "model": name}
                    return
                except Exception as exc:
                    log.warning(
                        "同网关热切提交失败，转重写网关配置 (sid=%s): %s",
                        live.sid, exc,
                    )
            # ── 网关变化（或同网关热切不可用）：让容器按目标模型重写
            # settings.json / 凭据，再下发 /model 触发 oh 进程内重建 API 客户端
            # （refresh_runtime_client）—— 跨网关同样无需重建进程/容器。
            # 顺序不可颠倒：oh 的 /model 会 save_settings()，必须在文件已是目标
            # 网关之后下发，否则会用旧网关回写。
            try:
                if live.adapter is None or not live.ready:
                    raise RuntimeError("会话后端未就绪")
                if live.warm_pool_index is None:
                    # 没有可通知的容器（池容器是网关的唯一事实源）→ 走重建兜底。
                    raise RuntimeError("会话未占用预暖池容器")
                # 按槽位索引定位（槽位登记的是派生会话 id，与 DB sid 不同）
                await self.pool.set_model(live.warm_pool_index, name)
                await self._submit_oh_line(
                    live, f"/model {name}", kind="command", track=False
                )
                loop = asyncio.get_running_loop()
                drained = await self._drain_command_echo(
                    live, loop.time() + _COMMAND_ECHO_TIMEOUT_SECONDS
                )
                log.info(
                    "模型热切成功（容器重写网关，未重建）(sid=%s): %s → %s%s",
                    live.sid, old_name, name,
                    "" if drained else "（命令回显排空超时，可能存在残留帧）",
                )
                await log_stream.log_event(
                    str(live.sid), "info",
                    f"[model] switched {old_name} -> {name} "
                    f"(path=rewrite_settings, drained={drained})",
                )
                yield {"type": "model_switched", "model": name}
                return
            except Exception as exc:
                log.warning(
                    "容器网关切换不可用，转重建兜底 (sid=%s): %s",
                    live.sid, exc,
                )
            # 跨网关（或热切不可用）：热重建 oh 进程 —— 沿用 idle 驱逐的
            # 停用路径，随后 rehydrate 重注水（--resume 恢复会话；live 对象
            # 复用，WS 连接与广播不受影响）。
            #
            # 与 create_session_from_existing 共用 per-sid 注册锁：会话「恢复 /
            # 再水化（re-arm）」与「模型切换重建」都会 teardown + spawn 同一会话。
            # 二者并发时后到者的 teardown 会杀掉前者正在启动的进程、覆盖注册表
            # 并使 WS 挂到孤儿 live（双进程 / SESSIONS_LIVE 计数错乱）。加锁后
            # 串行化：先到者完成重建，后到者拿到锁时经 is_live()/busy 判定复用。
            lock = self._registration_locks.setdefault(live.sid, asyncio.Lock())
            try:
                async with lock:
                    await self._teardown_process(live, graceful=False)
                    try:
                        live.state = transition(live.state, SessionState.COLD)
                    except IllegalTransition:
                        live.state = SessionState.COLD
                    SESSIONS_LIVE.dec()
                    await self.pool.release(live.sid)
                    await self._release_warm_pool_if_needed(live)
                    await self.rehydrate(live, db=db)
                await self._persist_status(live.sid, SessionStatus.LIVE)
                await log_stream.log_event(
                    str(live.sid), "info",
                    f"[model] switched {old_name} -> {name} (path=rebuild)",
                )
                # 不投 system 回执：下拉已由前端乐观更新，仅回投静默确认帧
                # model_switched 供前端校正显示态；失败路径才用 system 提示。
                yield {"type": "model_switched", "model": name}
                yield {"type": "session_ready"}
            except Exception as exc:
                log.exception("模型切换重建失败 (sid=%s)", live.sid)
                await log_stream.log_event(
                    str(live.sid), "error",
                    f"[model] switch rebuild failed {old_name} -> {name}: {exc}",
                )
                yield {
                    "type": "system",
                    "message": f"模型已保存为 {name}，但进程重建失败，请刷新页面重连",
                }
    
        @staticmethod
        def _current_model(live: LiveSession) -> str | None:
            """从 live.extra_args 提取当前 --model 取值。"""
            args = live.extra_args or []
            for i, arg in enumerate(args):
                if arg == "--model" and i + 1 < len(args):
                    return args[i + 1]
            return None
    
        @staticmethod
        def _gateway_args(model_name: str) -> tuple[str | None, str | None, str | None] | None:
            """模型实际注入的网关参数签名（与 _apply_model_gateway 注入语义一致）。

            返回 (base_url, api_key, api_format)；None 表示模型不在注册表或
            网关未配置（base_url 为空/TODO）——此时不注入网关参数，由 oh 回退
            容器默认。api_key 为占位（PLACEHOLDER）或空、api_format 为空时按
            "不注入"处理（None）。同网关判定：两模型签名全等。
            """
            entry = settings.get_model(model_name) if model_name else None
            if entry is None:
                return None
            if not entry.base_url or "TODO" in entry.base_url:
                return None
            return (
                entry.base_url,
                entry.api_key if (entry.api_key and "PLACEHOLDER" not in entry.api_key) else None,
                entry.api_format or None,
            )
    
        async def stream_turn(
            self,
            sid: uuid.UUID | str,
            text: str,
            *,
            db: AsyncSession,
            permission_mode: str | None = None,
            user_prompt: str | None = None,
            images: list[str] | None = None,
        ) -> AsyncGenerator[dict[str, Any], None]:
            """运行一轮对话：submit_line → 流式事件 → turn_complete。

            强制单写入者（已在运行时直接产出 busy 帧返回）与每轮超时（超时
            杀掉进程组）。收尾（持久化轮次 + 登记产物）发生在终态
            turn_complete/turn_error 帧产出之前，因此消费者即便在终态帧后
            break，仍会得到已持久化的轮次。

            user_prompt 为平台注入前的原始用户文本（如需求文档解析提示是
            后端拼接进 text 的，不落库、不回显历史），None 时回退 text。

            permission_mode（非 None 且与本会话当前策略不同）时，在提交
            用户文本前静默下发 /permissions set（命令回显不暴露前端）。
            """
            live = self.get(sid)
            if live.busy:
                yield {"type": "busy"}
                return
    
            # ── /model <name> 模型切换命令（前端通道②）──
            # 不启动 agent 轮次：拦截后校验 / 持久化 / 热重建 oh 进程并回执，
            # 绝不把命令作为用户消息发给 agent。
            # 严格边界匹配（见 _is_model_command）：/models 等普通输入必须
            # 落回正常轮次，否则前端乐观置位的 turnActive 永不解除。
            if _is_model_command(text):
                async for frame in self._handle_model_switch(live, text, db=db):
                    yield frame
                return
    
            # ── 中断后进程重建 ──
            # 被中断的 oh 进程运行时内存中含未闭合的 assistant tool_calls（工具结果
            # 因中断未回写）。复用该进程继续对话会把不完整历史发给 LLM API → 400。
            # 此处杀掉该进程并 --resume 从磁盘快照重启，丢弃运行时内存脏状态。
            # 重建成功继续正常提交流程；失败则终结本轮并提示重连。
            # 早退守卫：同一 live 上中断后重建已连续失败达上限 → 判定快照不可
            # 恢复，任何提交都直接引导开新会话，不再尝试重建/使用已损坏进程（打破
            # 提交→重建失败→重连→再失败 的死循环）。计数在 rehydrate 成功时清零
            # （见 supervisor.rehydrate），会话被重建为新 live 时自然从 0 起。
            if live._resume_failures >= settings.resume_failure_limit:
                await log_stream.log_event(
                    str(live.sid), "error",
                    f"[turn] 上下文重建已连续失败 {live._resume_failures} 次"
                    f"（上限 {settings.resume_failure_limit}），短路并引导开新会话",
                )
                yield {
                    "type": "turn_error",
                    "message": RESUME_EXHAUSTED_MSG,
                    "turn_index": live._turn_index,
                }
                return
            if live._interrupt_reset_pending:
                live._interrupt_reset_pending = False
                try:
                    await self._teardown_process(live, graceful=False)
                    try:
                        live.state = transition(live.state, SessionState.COLD)
                    except IllegalTransition:
                        live.state = SessionState.COLD
                    SESSIONS_LIVE.dec()
                    await self.pool.release(live.sid)
                    await self._release_warm_pool_if_needed(live)
                    await self.rehydrate(live, db=db)
                    await self._persist_status(live.sid, SessionStatus.LIVE)
                    await log_stream.log_event(
                        str(live.sid), "info",
                        "[turn] 中断后已重建后端（干净上下文）",
                    )
                except Exception as exc:
                    live._resume_failures += 1
                    log.exception("中断上下文重建失败 (sid=%s)", live.sid)
                    # 真实异常详情只落日志，绝不把 Python repr 透传给用户。
                    await log_stream.log_event(
                        str(live.sid), "error",
                        f"[turn] 中断上下文重建失败（第 {live._resume_failures} 次，"
                        f"上限 {settings.resume_failure_limit}）: {exc}",
                    )
                    if live._resume_failures >= settings.resume_failure_limit:
                        yield {
                            "type": "turn_error",
                            "message": RESUME_EXHAUSTED_MSG,
                        }
                    else:
                        yield {
                            "type": "turn_error",
                            "message": f"会话上下文重建失败，请{RESUME_RETRY_HINT}。",
                        }
                    return
    
            if live._turn_index >= settings.max_turns_per_session:
                yield {
                    "type": "turn_error",
                    "message": "已达单会话最大轮次上限，请开启新会话继续",
                }
                return
    
            live._busy = True
            live._assistant_buf.clear()
            live._turn_stdout.clear()
            live._turn_events.clear()
            live._turn_event_chars = 0
            # 模型异常催答额度随轮次重置（跨轮累计会让第二次提问直接失去自动重试）。
            live._model_retry_nudges = 0
            # 终态化互斥/幂等标记随新轮次重置。
            live._turn_finalizing = False
            live._turn_finalized = False
            # 落库/恢复保存点用原始用户文本：text 可能已由平台注入需求文档
            # 解析提示等内部内容（prompt 会回显给前端历史、写 turns.json
            # 存档、作为中断恢复上下文），内部拼接内容不得落库暴露。
            db_prompt = user_prompt or text
            # 本轮用户 prompt 作为保存点第一条记录（中断后恢复时据此接回上下文）。
            live._turn_events.append({"role": "user", "text": db_prompt})
    
            # ── turn_index 对齐 ──
            # 会话中断后重连复用 live（非 COLD 分支）时，内存 _turn_index 可能滞后于
            # 数据库 turn_count（上次轮次 RUNNING 残留、终态未推进）。滞后时先把
            # 残留 running 行终态化为 failed（避免历史永远卡在“执行中”），再以
            # 数据库 turn_count 为准推进 —— 否则重复索引违反 uq_turns_conv_idx
            # （“turn could not be persisted”）。
            turn_index = live._turn_index
            # 对齐块含 db 往返（await）：_busy 已在上面置位（互斥需要，不能后移），
            # 因此此处任何 DB 异常都必须就地释放 _busy —— 否则它永久卡在 True，
            # 会话之后所有提交/切换都只回 busy 帧且不产出终态帧（「请等待完成」
            # 死锁），只能靠进程重启或空闲驱逐恢复。
            try:
                conv = await db.get(Conversation, live.sid)
                if conv is not None and conv.turn_count > turn_index:
                    await db.execute(
                        update(ConversationTurn)
                        .where(
                            ConversationTurn.conversation_id == live.sid,
                            ConversationTurn.turn_index < conv.turn_count,
                            ConversationTurn.status == TurnStatus.RUNNING,
                        )
                        .values(
                            status=TurnStatus.FAILED,
                            error_message="重连导致轮次中断",
                            finished_at=datetime.now(timezone.utc),
                        )
                    )
                    await db.commit()
                    turn_index = conv.turn_count
                    live._turn_index = turn_index
            except Exception as exc:
                log.warning("轮次索引对齐失败 (sid=%s): %s", live.sid, exc)
                try:
                    await db.rollback()
                except Exception:
                    pass
                live._busy = False
                yield {"type": "turn_error", "message": "轮次初始化失败，请重试"}
                return
    
            # 将对话轮次行持久化为 RUNNING。加保护，使持久化失败
            # （如重复索引、SS 回归）绝不能将 ``_busy`` 卡死在 True
            # 且不发出终态帧。
            turn = ConversationTurn(
                conversation_id=live.sid,
                turn_index=turn_index,
                prompt=db_prompt,
                status=TurnStatus.RUNNING,
                # 显式给出开始时间（列有 server_default，但 Python 侧在
                # flush 前读不到）—— 产物定位以它为本轮时间下界，判断
                # 文件是不是本轮写的。
                started_at=datetime.now(timezone.utc),
            )
            live._current_turn = turn
            try:
                db.add(turn)
                if conv is None:
                    conv = await db.get(Conversation, live.sid)
                if conv is not None:
                    conv.turn_count = turn_index + 1
                    conv.last_active_at = datetime.now(timezone.utc)
                await db.commit()
                await db.refresh(turn)
            except Exception as exc:
                log.warning("轮次持久化失败 (sid=%s): %s", live.sid, exc)
                try:
                    await db.rollback()
                except Exception:
                    pass
                live._busy = False
                yield {"type": "turn_error", "message": "轮次无法持久化"}
                return
    
            loop = asyncio.get_running_loop()
            turn_t0 = loop.time()
            deadline = loop.time() + settings.turn_timeout_seconds
            # 登记本轮消费任务：teardown 时据此 cancel/await，避免 adapter
            # 置空后事件泵继续解引用 live.adapter.events。
            live._turn_task = asyncio.current_task()
            try:
                with track_turn():
                    if live.adapter is None:
                        raise SessionNotFound(sid)
                    # 容器就绪泵：oh 未发 ready 前不 submit_line —— 否则会创建
                    # 空 prompt 的 phantom turn（RUNNING 卡死）且 oh 不响应。
                    # 等待期间把 ready 事件转发为 session_ready 帧，让前端结束
                    # 「模型思考中」占位并进入 live 态（等待容器归入模型思考）。
                    if not live.ready:
                        startup_err = await self._pump_until_ready(live, deadline)
                        if startup_err is not None:
                            if live.process:
                                await live.process.kill_group()
                            await log_stream.log_event(
                                str(live.sid), "error",
                                f"[turn] 轮次失败 轮次={turn_index}: 启动错误 — {startup_err}",
                            )
                            await self._finalize_turn(
                                live, turn, db, TurnStatus.FAILED, startup_err
                            )
                            yield {"type": "turn_error", "message": startup_err, "turn_index": turn_index}
                            return
                        yield {"type": "session_ready"}
                    # 上一行未收尾（消费端提前 break / teardown 边界）：先等它
                    # 收尾，再发权限命令/恢复上下文/用户文本。pending 为真时
                    # 禁止 _discard_pending_events 盲扫。
                    if live._line_pending:
                        await log_stream.log_event(
                            str(live.sid), "info",
                            f"[turn] 提交前等待上一行收尾 轮次={turn_index}"
                            f" line_seq={live._line_seq}",
                        )
                        yield {
                            "type": "system",
                            "message": "正在收尾上一轮，请稍候…",
                        }
                        pending_res = await self._await_line_complete(
                            live,
                            loop.time() + settings.line_complete_drain_seconds,
                            reason="pending-before-submit",
                        )
                        if pending_res != "complete":
                            await log_stream.log_event(
                                str(live.sid), "error",
                                f"[turn] 上一行未收尾（{pending_res}）轮次={turn_index}，"
                                "拒绝提交并重置会话",
                            )
                            if pending_res == "timeout" and live.process:
                                await live.process.kill_group()
                            finalize_result = await self._finalize_turn(
                                live, turn, db,
                                TurnStatus.INTERRUPTED
                                if pending_res == "tearing_down"
                                else TurnStatus.FAILED,
                                None if pending_res == "tearing_down"
                                else "上一轮未收尾，会话已重置，请重试",
                            )
                            if pending_res in ("eof", "timeout"):
                                await self._handle_crash(live)
                            # 帧的 interrupted 以 DB 实际终态为准：另一路可能
                            # 已抢先完成迁移，不能拿本分支的 target 冒充事实。
                            if finalize_result.status is TurnStatus.INTERRUPTED:
                                yield {
                                    "type": "turn_complete", "turn_index": turn_index,
                                    "interrupted": True,
                                    "has_artifact": finalize_result.has_artifact,
                                    "filename": (turn.artifacts or {}).get("filename"),
                                }
                            elif pending_res == "tearing_down":
                                yield {
                                    "type": "turn_complete", "turn_index": turn_index,
                                    "interrupted": False,
                                    "has_artifact": finalize_result.has_artifact,
                                    "filename": (turn.artifacts or {}).get("filename"),
                                }
                            else:
                                yield {
                                    "type": "turn_error",
                                    "message": "上一轮未收尾，会话已重置，请重试",
                                    "turn_index": turn_index,
                                    "has_artifact": finalize_result.has_artifact,
                                }
                            return
                    # 静默切换执行策略：先于用户文本下发内部命令并丢弃其回显，
                    # 再提交用户消息（切换配置不暴露给前端）。
                    # 对比基准是容器实际模式（container_permission_mode，初始
                    # full_auto），而非会话策略 —— 否则会话创建时策略即为目标
                    # 模式（default==default）会跳过切换，容器始终 full_auto，
                    # mutating 工具不产生 modal_request，审批流程永不触发。
                    # 未携带 permission_mode 的提交（如 REST 兜底）按会话策略同步。
                    target_mode = permission_mode or live.permission_policy
                    if target_mode is not None and target_mode != live.container_permission_mode:
                        await self._switch_permission_mode(
                            live, target_mode, deadline
                        )
                        live.container_permission_mode = target_mode
                        live.permission_policy = target_mode
                        try:
                            conv = await db.get(Conversation, live.sid)
                            if conv is not None:
                                conv.permission_policy = target_mode
                                await db.commit()
                        except Exception as exc:
                            log.warning(
                                "权限策略持久化失败 (sid=%s): %s",
                                live.sid, exc,
                            )
                    # ── 恢复时注入中断上下文（每个中断轮次只接回一次）──
                    # 若该会话最近一轮是被中断的、且平台侧存有 recovered_context
                    # 保存点，在用户真实提交之前先向 oh 下发一段「上下文续接」内部
                    # 指令，使设计智能体接得上上一个任务。它只复述语义正确事件
                    # （用户诉求 / assistant 文本 / 工具调用结果），不含未闭合的
                    # tool_calls 原始消息，故不会触发 LLM API 400。该指令对用户
                    # 不可见（前端按 context_recovered 展示提示条）。
                    #
                    # 用「消费水位」而非「是否已注入」的布尔量：注入后水位抬到该
                    # 中断轮次，后续轮次不再注入（同一中断只接回一次，否则每轮都
                    # 会重述一遍进度）；再次中断会产生更高的轮次索引，水位被超过
                    # 即重新触发注入 —— 保证**每次**中断都能接回，而不会变成
                    # 「一次注入、终身免疫」。
                    # 恢复上下文不再单独 submit（那会多出一条 oh 行，其
                    # line_complete 可能晚到并污染用户轮次），而是拼在用户
                    # 文本前面作为同一条行提交。
                    recovery_prefix: str | None = None
                    if live._turn_index > 0:
                        # 仅「非首轮」才尝试恢复上下文：全新会话首轮（_turn_index==0）
                        # 没有任何前置轮次，查询 INTERRUPTED 上下文既无意义、也可能误
                        # 注入同一会话更早遗留的中断行（见日志「提交前莫名找了一次中断
                        # 上下文」）。恢复会话（turn_count>0 或走中断重建分支）其
                        # _turn_index 已被恢复为 >0，仍会正常触发注入。
                        recovery = await _load_recovery_context(live, db)
                        if recovery is None:
                            # 查不到可恢复的中断轮次（无 INTERRUPTED 行或
                            # recovered_context 为空/解析失败）：留痕便于排查
                            # 「为何未注入」，避免静默跳过。
                            await log_stream.log_event(
                                str(live.sid), "info",
                                f"[recovery] 未找到可注入的中断上下文 轮次={turn_index}"
                                f"（无 INTERRUPTED 轮次或 recovered_context 为空）",
                            )
                        else:
                            interrupt_turn, recovery_ctx = recovery
                            if interrupt_turn <= live._recovery_consumed_turn:
                                # 该中断的上下文已在更早的轮次接回过：不重复注入。
                                await log_stream.log_event(
                                    str(live.sid), "info",
                                    f"[recovery] 跳过：轮次={interrupt_turn} 的中断上下文"
                                    f"已注入过（水位={live._recovery_consumed_turn}）",
                                )
                            else:
                                live._recovery_consumed_turn = interrupt_turn
                                # 不在这里单独 submit；拼到用户文本前面，作为
                                # 同一条 oh 行提交，避免多出一条 line_complete。
                                recovery_prefix = recovery_ctx
                                yield {"type": "context_recovered", "message": recovery_ctx}
                                # 把注入的恢复上下文内容落会话日志，便于排查「是否注入 /
                                # 注入了什么」。与 [turn] / [oh-assistant] 日志同源。
                                await log_stream.log_event(
                                    str(live.sid), "info",
                                    f"[recovery] 已并入用户行 轮次={turn_index}"
                                    f"（接回轮次={interrupt_turn}）\n"
                                    f"{recovery_ctx}",
                                )
                    # 恢复上下文与用户文本合并为一条行：只有一个 line_complete，
                    # 不会再出现“恢复行的哨兵晚到、被用户轮次消费”的错配。
                    submit_text = (
                        f"{recovery_prefix}\n\n{text}"
                        if recovery_prefix
                        else text
                    )
                    # 本轮尚未提交，队列里已到达的帧必然属于更早的输入（上一条消息的
                    # 余帧、/model 与 /permissions 的命令回显等）；留着会被本轮的收尾
                    # 判定消费 —— 首帧 line_complete 会把本轮判成「秒完成、零输出」。
                    # 只有确认无 pending 行时才允许盲扫；队列里的 line_complete
                    # 属于待收尾的行，盲扫会把唯一边界哨兵丢掉。
                    if not live._line_pending:
                        dropped = _discard_pending_events(live)
                        if dropped:
                            await log_stream.log_event(
                                str(live.sid), "warning",
                                f"[turn] 提交前丢弃残留事件 {dropped} 条（轮次={turn_index}）",
                            )
                    image_attachments = (
                        await asyncio.to_thread(self._build_images, images)
                        if images
                        else None
                    ) or None
                    # OpenHarness 纯文本回退会把 ImageBlock 替换成 TextBlock 并用 "".join 拼接；
                    # 有图时在末尾补空行，避免用户文字与 [Image description via ...] 粘连在同一行。
                    submit_payload = (
                        f"{submit_text.rstrip()}\n\n"
                        if image_attachments and submit_text
                        else submit_text
                    )
                    await self._submit_oh_line(live, submit_payload, kind="user", images=image_attachments)
                    turn_t0 = loop.time()
                    tool_t0: dict[str, float] = {}
                    log.info(
                        "轮次已提交 (sid=%s 轮次=%d 字符数=%d line_seq=%d recovery=%s)",
                        live.sid, turn_index, len(submit_text), live._line_seq,
                        bool(recovery_prefix),
                    )
                    await log_stream.log_event(
                        str(live.sid), "info",
                        f"[turn] 已提交 轮次={turn_index} 字符数={len(submit_text)} "
                        f"line_seq={live._line_seq} recovery={bool(recovery_prefix)} "
                        f"提示词={_clip_text(text)}",
                    )
                    # 内联事件泵，确保在终态 yield 之前完成收尾。
                    # oh 事件落盘：操作/消息摘要写入会话日志（与前端推送
                    # 解耦），assistant_delta 高频流式累积合并避免刷屏。
                    delta_buf: list[str] = []
                    # 本轮是否已出现上游错误事件（oh 的 error 事件）。error 只是中间帧：
                    # oh 之后仍会补发 line_complete 收尾，若不记住它，本轮会被按
                    # COMPLETED 落库（界面已弹错误、DB 却记成功，失败信息丢失）。
                    turn_error_message: str | None = None
                    # 结构化终态码（目前仅 approval_timeout；供前端优先按 code 判定）。
                    turn_error_code: str | None = None

                    async def _fail_terminal(
                        message: str, *, interrupted: bool = False
                    ) -> dict[str, Any]:
                        """finalize 本轮并返回终态帧；turn_error 只在 finalize 之后发。

                        帧型以 DB 实际终态为准：并发中断可能已抢先把本轮写成
                        INTERRUPTED，此时应发 turn_complete(interrupted) 而不是
                        turn_error，否则前端显示失败、DB 却是中断。
                        """
                        finalize_result = await self._finalize_turn(
                            live, turn, db,
                            TurnStatus.INTERRUPTED
                            if (interrupted or live._interrupting)
                            else TurnStatus.FAILED,
                            None if interrupted else message,
                        )
                        if finalize_result.status is TurnStatus.INTERRUPTED:
                            return {
                                "type": "turn_complete",
                                "turn_index": turn_index,
                                "interrupted": True,
                                "has_artifact": finalize_result.has_artifact,
                                "filename": (turn.artifacts or {}).get("filename"),
                            }
                        if interrupted:
                            return {
                                "type": "turn_complete",
                                "turn_index": turn_index,
                                "interrupted": False,
                                "has_artifact": finalize_result.has_artifact,
                                "filename": (turn.artifacts or {}).get("filename"),
                            }
                        return {
                            "type": "turn_error",
                            "message": message,
                            "turn_index": turn_index,
                            "has_artifact": finalize_result.has_artifact,
                        }

                    # "Session is busy" 说明这一行根本没被 oh 接受：最多重试一次，
                    # 避免在错误分支里无限重提。
                    session_busy_retries = 0
                    while True:
                        if live._tearing_down:
                            if delta_buf:
                                await log_stream.log_event(
                                    str(live.sid), "info",
                                    f"[oh-assistant] "
                                    f"{_clip_text(''.join(delta_buf), _DELTA_LOG_CHARS)}",
                                )
                            if turn.status is TurnStatus.RUNNING:
                                finalize_result = await self._finalize_turn(
                                    live, turn, db, TurnStatus.INTERRUPTED, None
                                )
                                yield {
                                    "type": "turn_complete", "turn_index": turn_index,
                                    "interrupted": (
                                        finalize_result.status is TurnStatus.INTERRUPTED
                                    ),
                                    "has_artifact": finalize_result.has_artifact,
                                    "filename": (turn.artifacts or {}).get("filename"),
                                }
                            return
                        adapter = live.adapter
                        if adapter is None:
                            # teardown 竞态：adapter 已被置空。绝不在这里解引用
                            # live.adapter.events（NoneType 的直接来源）。
                            await log_stream.log_event(
                                str(live.sid), "warning",
                                f"[turn] 轮次中 adapter 已释放 轮次={turn_index}，按中断收尾",
                            )
                            finalize_result = await self._finalize_turn(
                                live, turn, db,
                                TurnStatus.INTERRUPTED if live._interrupting
                                else TurnStatus.FAILED,
                                "会话已释放，请重试",
                            )
                            if finalize_result.status is TurnStatus.INTERRUPTED:
                                yield {
                                    "type": "turn_complete",
                                    "turn_index": turn_index,
                                    "interrupted": True,
                                    "has_artifact": finalize_result.has_artifact,
                                    "filename": (turn.artifacts or {}).get("filename"),
                                }
                            else:
                                yield {
                                    "type": "turn_error",
                                    "message": "会话已释放，请重试",
                                    "turn_index": turn_index,
                                    "has_artifact": finalize_result.has_artifact,
                                }
                            return
                        timeout = max(0.1, deadline - loop.time())
                        try:
                            event = await asyncio.wait_for(
                                adapter.events.get(), timeout=timeout
                            )
                        except asyncio.TimeoutError:
                            if delta_buf:
                                await log_stream.log_event(
                                    str(live.sid), "info",
                                    f"[oh-assistant] "
                                    f"{_clip_text(''.join(delta_buf), _DELTA_LOG_CHARS)}",
                                )
                            if live.process:
                                await live.process.kill_group()
                            await log_stream.log_event(
                                str(live.sid), "error",
                                f"[turn] 超时 轮次={turn_index} 超过 {settings.turn_timeout_seconds}秒 "
                                f"elapsed_ms={int((loop.time() - turn_t0) * 1000)} — 进程组已杀死",
                            )
                            # 主动中断落在本分支（异常收尾）：归为 INTERRUPTED 以保留
                            # recovered_context 供恢复接回。
                            if live._interrupting:
                                live._interrupting = False
                                await self._finalize_turn(live, turn, db, TurnStatus.INTERRUPTED, None)
                            else:
                                await self._finalize_turn(live, turn, db, TurnStatus.TIMED_OUT, "轮次超时")
                            # 进程已杀死，必须按崩溃收敛（顺序同 EOF 分支：先终态化注册产物，
                            # 再释放）：转 COLD + 归还池槽位 + 丢弃残留帧。否则会话停留在
                            # WARM 且占着槽位，下一次提交会先读到被截断的帧（``None`` 被当成
                            # 「进程意外退出」、delta 污染回答），后续切模/重注水也拿不到容器。
                            await self._handle_crash(live)
                            yield {"type": "turn_error", "message": "轮次超时"}
                            return
                        if event is None:
                            # teardown 主动注入的 EOF 哨兵：按中断收尾，不要走
                            # _handle_crash（否则会与拆除路径双重收尾）。
                            if live._tearing_down:
                                if delta_buf:
                                    await log_stream.log_event(
                                        str(live.sid), "info",
                                        f"[oh-assistant] "
                                        f"{_clip_text(''.join(delta_buf), _DELTA_LOG_CHARS)}",
                                    )
                                if turn.status is TurnStatus.RUNNING:
                                    finalize_result = await self._finalize_turn(
                                        live, turn, db, TurnStatus.INTERRUPTED, None
                                    )
                                    yield {
                                        "type": "turn_complete", "turn_index": turn_index,
                                        "interrupted": (
                                            finalize_result.status is TurnStatus.INTERRUPTED
                                        ),
                                        "has_artifact": finalize_result.has_artifact,
                                        "filename": (turn.artifacts or {}).get("filename"),
                                    }
                                return
                            # stdout EOF —— 崩溃 → FAILED + COLD。
                            if delta_buf:
                                await log_stream.log_event(
                                    str(live.sid), "info",
                                    f"[oh-assistant] "
                                    f"{_clip_text(''.join(delta_buf), _DELTA_LOG_CHARS)}",
                                )
                            # 先终态化、再收敛 COLD：崩溃前已写入工作区的文件仍应登记
                            # 产物并推送预览。_handle_crash 会释放池容器并清空
                            # live.process —— 容器 deactivate 后 /artifacts/upload
                            # 返回 409、slot 也取不到，因此注册必须在释放之前完成。
                            # 主动中断若反常地落到 EOF 分支（SIGINT 后 oh 未正常收尾），
                            # 归为 INTERRUPTED 以保留 recovered_context。
                            was_interrupting = live._interrupting
                            if was_interrupting:
                                live._interrupting = False
                                finalize_result = await self._finalize_turn(
                                    live, turn, db, TurnStatus.INTERRUPTED, None
                                )
                            else:
                                finalize_result = await self._finalize_turn(
                                    live, turn, db, TurnStatus.FAILED,
                                    "后端进程意外退出",
                                )
                            await self._handle_crash(live)
                            await log_stream.log_event(
                                str(live.sid), "error",
                                f"[turn] 轮次失败 轮次={turn_index} "
                                f"elapsed_ms={int((loop.time() - turn_t0) * 1000)}: 后端进程意外退出",
                            )
                            if finalize_result.status is TurnStatus.INTERRUPTED:
                                # 主动中断后 oh 以 EOF 收尾（SIGINT 后未正常发
                                # line_complete）：中断语义优先，回 turn_complete
                                # （interrupted=True），前端据此显示「轮次已中断」，
                                # 不再下发 turn_error 崩溃报错。
                                yield {
                                    "type": "turn_complete", "turn_index": turn_index,
                                    "interrupted": True,
                                    "has_artifact": finalize_result.has_artifact,
                                    "filename": (turn.artifacts or {}).get("filename"),
                                }
                            elif was_interrupting:
                                # 目标是中断但另一路已写成其他终态：按实际状态
                                # 发完成帧，不谎报中断。
                                yield {
                                    "type": "turn_complete", "turn_index": turn_index,
                                    "interrupted": False,
                                    "has_artifact": finalize_result.has_artifact,
                                    "filename": (turn.artifacts or {}).get("filename"),
                                }
                            else:
                                yield {"type": "turn_error", "message": "后端进程意外退出", "turn_index": turn_index, "has_artifact": finalize_result.has_artifact}
                            return
                        if event.type == "assistant_delta":
                            delta_buf.append(event.message or "")
                            if sum(len(s) for s in delta_buf) >= _DELTA_LOG_CHARS:
                                await log_stream.log_event(
                                    str(live.sid), "info",
                                    f"[oh-assistant] "
                                    f"{_clip_text(''.join(delta_buf), _DELTA_LOG_CHARS)}",
                                )
                                delta_buf.clear()
                        elif event.type == "assistant_complete":
                            # assistant_complete 携带权威全文，与已打印的流式 delta
                            # 内容重复：delta_buf 有残留则补打印，否则不再经
                            # _event_log_line 输出（其 assistant_complete 分支返回
                            # None），避免同一段消息在日志中出现两次。
                            if delta_buf:
                                await log_stream.log_event(
                                    str(live.sid), "info",
                                    f"[oh-assistant] "
                                    f"{_clip_text(''.join(delta_buf), _DELTA_LOG_CHARS)}",
                                )
                                delta_buf.clear()
                            elif event.message:
                                await log_stream.log_event(
                                    str(live.sid), "info",
                                    f"[oh-assistant] "
                                    f"{_clip_text(event.message, _DELTA_LOG_CHARS)}",
                                )
                        else:
                            if delta_buf:
                                await log_stream.log_event(
                                    str(live.sid), "info",
                                    f"[oh-assistant] "
                                    f"{_clip_text(''.join(delta_buf), _DELTA_LOG_CHARS)}",
                                )
                                delta_buf.clear()
                            tool_elapsed_ms: int | None = None
                            if event.type == "tool_started":
                                tool_t0[event.tool_name or ""] = loop.time()
                            elif event.type == "tool_completed":
                                started = tool_t0.pop(event.tool_name or "", None)
                                if started is not None:
                                    tool_elapsed_ms = int((loop.time() - started) * 1000)
                            summary = _event_log_line(event, elapsed_ms=tool_elapsed_ms)
                            if summary:
                                await log_stream.log_event(
                                    str(live.sid), "info", summary,
                                )
                            # 工具过程明细 + 中断轮次保存点：把工具调用/结果这类
                            # "语义正确"事件单独累积（与高频 assistant_delta 区
                            # 分，避免刷屏），两处消费：
                            #   1. 轮次终态时落 turn_events 表 → 历史回显；
                            #   2. 异常终态时写 recovered_context → 恢复上下文。
                            # 安全说明：这里记录的是**平台侧观察事件的文本复述**
                            # （工具名 + 入参/结果），不是 oh 进程内存里未闭合的
                            # tool_calls 原始消息结构；恢复时以纯文本用户指令注入
                            # （submit_line），不经消息数组重建，故不触发 LLM
                            # API 400。入参/结果经裁剪后累积，单轮有硬上界。
                            if event.type == "tool_started":
                                append_turn_event(
                                    live,
                                    {
                                        "role": "tool",
                                        "kind": "call",
                                        "tool": event.tool_name,
                                        "input": _trim_tool_input(event.tool_input),
                                    },
                                )
                            elif event.type == "tool_completed":
                                append_turn_event(
                                    live,
                                    {
                                        "role": "tool",
                                        "kind": "result",
                                        "tool": event.tool_name,
                                        "is_error": bool(event.is_error),
                                        "output": _trim_tool_output(event.output),
                                    },
                                )
                        if event.type == "modal_request" and event.modal:
                            modal_kind = (event.modal.get("kind") or "")
                            if modal_kind == "question":
                                # 用户询问（ask_user_question / 澄清问题）：无论
                                # full_auto 还是 default 都必须等待用户回复——前端
                                # 始终渲染问答卡片，自动空答会让模型拿到无效答案。
                                # 走 _await_approval 向客户端推送 approval_request
                                # 帧（kind=question），由用户作答后 respond_approval
                                # 经适配器回传 answer。
                                await self._await_approval(live, event)
                            elif live.permission_policy == "full_auto":
                                # full_auto 无值守策略：自动批准 permission 类请求，
                                # 不向客户端发审批帧（前端 full_auto 不渲染审批框，
                                # 后端若在此等待必 300s 超时被自动拒绝）。skill 启动
                                # 等 modal 确认不受容器 settings.json 的
                                # permission.mode 控制仍会触发 —— 此处兜底自动放行，
                                # 避免轮次卡死。
                                await self._auto_approve_modal(live, event)
                            else:
                                await self._await_approval(live, event)
                        if event.type == "line_complete":
                            # 只认「有 pending 行」的 line_complete。旧行/重复
                            # 哨兵直接丢弃，绝不用它结束当前轮次（P0-A）。
                            if not live._line_pending:
                                live._stale_line_completes += 1
                                await log_stream.log_event(
                                    str(live.sid), "warning",
                                    f"[turn] 忽略陈旧 line_complete 轮次={turn_index}"
                                    f"（无 pending 行，累计 "
                                    f"{live._stale_line_completes}）",
                                )
                                continue
                            if live._line_kind == "command":
                                # 内部命令的收尾由 _drain_command_echo 消费；
                                # 漏到这里也不能结束用户轮次。
                                live._line_pending = False
                                live._line_kind = None
                                continue
                            live._line_pending = False
                            live._line_kind = None
                            # 本轮出现过上游错误时，line_complete 只是 oh 的收尾哨兵、
                            # 不代表执行成功。模型侧错误（error 事件，进程仍活着）
                            # 归为 INTERRUPTED：与用户主动中断同走「保留上下文、下次
                            # 提交自动接回」路径（进程崩溃/超时另走 EOF/Timeout 分支，
                            # 仍为 FAILED/TIMED_OUT）。
                            if turn_error_message is not None:
                                await log_stream.log_event(
                                    str(live.sid), "error",
                                    f"[turn] 失败 轮次={turn_index} "
                                    f"elapsed_ms={int((loop.time() - turn_t0) * 1000)}: {turn_error_message}",
                                )
                                finalize_result = await self._finalize_turn(
                                    live, turn, db,
                                    TurnStatus.INTERRUPTED if live._interrupting
                                    else TurnStatus.FAILED,
                                    turn_error_message,
                                )
                                # 终态帧：turn_error 只在 finalize 之后发出，
                                # 与消费端 break 语义一致（P1-C）。并发中断已把
                                # 本轮写成 INTERRUPTED 时改发 turn_complete，
                                # 避免前端报失败而 DB 是中断。
                                if finalize_result.status is TurnStatus.INTERRUPTED:
                                    yield {
                                        "type": "turn_complete", "turn_index": turn_index,
                                        "interrupted": True,
                                        "has_artifact": finalize_result.has_artifact,
                                        "filename": (turn.artifacts or {}).get("filename"),
                                    }
                                    return
                                frame = {
                                    "type": "turn_error",
                                    "message": turn_error_message,
                                    "turn_index": turn_index,
                                    "has_artifact": finalize_result.has_artifact,
                                }
                                if turn_error_code is not None:
                                    frame["code"] = turn_error_code
                                yield frame
                                return
                            # 用户主动中断：line_complete 实为中断收尾，改以
                            # INTERRUPTED 终态化（写入 recovered_context，便于恢复
                            # 会话时接回上下文），而非 COMPLETED。
                            if live._interrupting:
                                live._interrupting = False
                                finalize_result = await self._finalize_turn(
                                    live, turn, db, TurnStatus.INTERRUPTED, None
                                )
                                yield {
                                    "type": "turn_complete", "turn_index": turn_index,
                                    "interrupted": (
                                        finalize_result.status is TurnStatus.INTERRUPTED
                                    ),
                                    "has_artifact": finalize_result.has_artifact,
                                    "filename": (turn.artifacts or {}).get("filename"),
                                }
                            else:
                                finalize_result = await self._finalize_turn(
                                    live, turn, db, TurnStatus.COMPLETED, None
                                )
                                if finalize_result.status is TurnStatus.COMPLETED:
                                    # 「已完成」只在 DB 真的是 COMPLETED 时打；
                                    # 不再抢在 _interrupting 判断前无条件输出，
                                    # 避免中断收尾的日志里混入假「已完成」。
                                    await log_stream.log_event(
                                        str(live.sid), "info",
                                        f"[turn] 已完成 轮次={turn_index} "
                                        f"elapsed_ms={int((loop.time() - turn_t0) * 1000)}",
                                    )
                                yield {
                                    "type": "turn_complete", "turn_index": turn_index,
                                    "interrupted": (
                                        finalize_result.status is TurnStatus.INTERRUPTED
                                    ),
                                    "has_artifact": finalize_result.has_artifact,
                                    "filename": (turn.artifacts or {}).get("filename"),
                                }
                            return
                        # 审批超时：合成事件先到、oh 行稍后才收尾。只挂起终态
                        # 文案，等 line_complete 到了再 finalize + turn_error。
                        if event.type == "approval_timeout":
                            turn_error_message = event.message or "审批请求超时，已视为拒绝"
                            turn_error_code = "approval_timeout"
                            await log_stream.log_event(
                                str(live.sid), "warning",
                                f"[turn] 审批超时 轮次={turn_index}，等待行收尾",
                            )
                            continue
                        # 模型侧 error 事件：先收尾失败行，再决定催答/终态。
                        # 不再做「非阻塞 discard + 立刻 nudge」——那会把失败行的
                        # line_complete 留给当前轮次收尾（P0-A 的根因）。
                        if event.type == "error":
                            # 先用**原文**分类，再翻译：_RETRIABLE_MODEL_ERRORS 靠
                            # oh 英文原文命中（翻译表同时登记了中文，作兜底）。
                            kind = _retriable_model_error_kind(event.message)
                            zh = _oh_error_zh(event.message)
                            if kind is None:
                                kind = _retriable_model_error_kind(zh)

                            # Session is busy：本次 submit 没被 oh 接受，不能把
                            # 随后到达的 line_complete 当成它的收尾。
                            if "session is busy" in (event.message or "").lower():
                                live._line_pending = False
                                live._line_kind = None
                                session_busy_retries += 1
                                await log_stream.log_event(
                                    str(live.sid), "warning",
                                    f"[turn] oh 返回 Session is busy 轮次={turn_index}"
                                    f"（第 {session_busy_retries} 次），等待后重提",
                                )
                                if session_busy_retries <= 1:
                                    await asyncio.sleep(0.2)
                                    await self._submit_oh_line(
                                        live, submit_payload, kind="user", images=image_attachments
                                    )
                                    continue
                                msg = "会话状态已重置，请重试"
                                self._note_model_error_event(live, msg)
                                frame = await _fail_terminal(msg)
                                # 重试仍 busy：强制收敛 COLD，下一次提交走干净
                                # rehydrate，避免新行继续撞在未收尾的 oh 进程上。
                                await self._handle_crash(live)
                                yield frame
                                return

                            # 先消费失败行自己的 line_complete（P0-A 的关键）。
                            res = await self._await_line_complete(
                                live,
                                loop.time() + settings.line_complete_drain_seconds,
                                reason="failed-line",
                            )

                            if (
                                kind is not None
                                and live._model_retry_nudges < settings.empty_reply_retry_limit
                                and res == "complete"
                            ):
                                live._model_retry_nudges += 1
                                await self._submit_oh_line(
                                    live, EMPTY_REPLY_NUDGE, kind="nudge"
                                )
                                # 重答至少留一份独立预算，但不夺走本轮剩余时间。
                                deadline = max(
                                    deadline,
                                    loop.time()
                                    + settings.empty_reply_retry_timeout_seconds,
                                )
                                await log_stream.log_event(
                                    str(live.sid), "warning",
                                    f"[turn] 模型异常自动催答 轮次={turn_index}"
                                    f" 原因={kind}"
                                    f"（第 {live._model_retry_nudges} 次，"
                                    f"上限 {settings.empty_reply_retry_limit}）",
                                )
                                yield {
                                    "type": "turn_retrying",
                                    "reason": kind,
                                    "attempt": live._model_retry_nudges,
                                    "message": _retrying_message(
                                        kind,
                                        live._model_retry_nudges,
                                        settings.empty_reply_retry_limit,
                                    ),
                                    "turn_index": turn_index,
                                }
                                continue

                            # 不可催答 / 额度用尽 / 失败行收尾异常：统一终态。
                            if kind is not None and live._model_retry_nudges:
                                msg = _retry_exhausted_hint(live._model_retry_nudges)
                            else:
                                msg = zh or "后端错误"
                            self._note_model_error_event(live, msg)
                            await log_stream.log_event(
                                str(live.sid), "error",
                                f"[turn] 失败 轮次={turn_index} "
                                f"elapsed_ms={int((loop.time() - turn_t0) * 1000)}: {msg}"
                                f"（失败行收尾={res}）",
                            )
                            if res == "timeout" and live.process:
                                await live.process.kill_group()
                            if res in ("eof", "timeout"):
                                frame = await _fail_terminal(msg)
                                await self._handle_crash(live)
                                yield frame
                                return
                            if res == "tearing_down":
                                yield await _fail_terminal(msg, interrupted=True)
                                return
                            # res == "complete"：失败行已收尾，立即 finalize 终态。
                            yield await _fail_terminal(msg)
                            return
                        frame = self._map_event(live, event, turn_index)
                        if frame is not None:
                            if frame.get("type") == "turn_error":
                                # 兜底：turn_error 必须等当前行 line_complete 后
                                # 由统一收尾发出，不能在这里中途 yield（否则消费端
                                # 会提前 break，留下 RUNNING 行）。
                                turn_error_message = (
                                    frame.get("message") or "模型调用失败"
                                )
                                await log_stream.log_event(
                                    str(live.sid), "warning",
                                    f"[turn] 收到中途 turn_error 轮次={turn_index}，"
                                    "延后到行收尾",
                                )
                                continue
                            yield frame
            except asyncio.CancelledError:
                # 先拿 CAS 结果再打日志：另一路（含 _finalize_interrupted_turn）
                # 可能已把本轮写成其他终态，不能先喊「已中断」再发现 DB 不是。
                finalize_result = await self._finalize_turn(
                    live, turn, db, TurnStatus.INTERRUPTED, None
                )
                if finalize_result.status is TurnStatus.INTERRUPTED:
                    await log_stream.log_event(
                        str(live.sid), "warning",
                        f"[turn] 已中断 轮次={turn_index} "
                        f"elapsed_ms={int((loop.time() - turn_t0) * 1000)}",
                    )
                yield {
                    "type": "turn_complete", "turn_index": turn_index,
                    "interrupted": (
                        finalize_result.status is TurnStatus.INTERRUPTED
                    ),
                    "has_artifact": finalize_result.has_artifact,
                    "filename": (turn.artifacts or {}).get("filename"),
                }
                raise
            except ConnectionError as exc:
                # 桥接断开（write_line 失败即报错，不静默丢弃）：立即终结轮次并收敛 COLD，
                # 客户端重连走 re-arm 重建 —— 避免用户空等到 turn_timeout。
                log.warning("轮次 %s 桥接断开: %s", live.sid, exc)
                await log_stream.log_event(
                    str(live.sid), "error",
                    f"[turn] 轮次失败 轮次={turn_index} "
                    f"elapsed_ms={int((loop.time() - turn_t0) * 1000)}: 后端桥接断开 — {exc}",
                )
                await self._finalize_turn(
                    live, turn, db, TurnStatus.FAILED, "后端桥接断开，请重新发送消息"
                )
                await self._handle_crash(live)
                yield {
                    "type": "turn_error",
                    "message": "会话连接中断，已自动保存进度。请重新发送消息（将自动恢复会话）",
                }
            except Exception as exc:
                log.exception("轮次失败: %s", exc)
                await log_stream.log_event(
                    str(live.sid), "error",
                    f"[turn] 轮次失败 轮次={turn_index} "
                    f"elapsed_ms={int((loop.time() - turn_t0) * 1000)}: {exc}",
                )
                # 异常原文只进日志（上面两行）：直接给用户看既是一整段英文，
                # 又可能带内部路径/参数；历史页因此也不再出现无法执行的英文错误。
                generic_error = "模型异常，请稍后重试或切换其它模型"
                await self._finalize_turn(live, turn, db, TurnStatus.FAILED, generic_error)
                yield {
                    "type": "turn_error",
                    "message": generic_error,
                    "turn_index": turn_index,
                }
            except GeneratorExit:
                # 消费端提前关闭生成器（例如在中间帧 break）：兜底把 RUNNING
                # 行落成 INTERRUPTED，避免 DB 永久卡「执行中」、_turn_index 不前进。
                try:
                    if turn.status is TurnStatus.RUNNING:
                        await self._finalize_turn(
                            live, turn, db, TurnStatus.INTERRUPTED, None
                        )
                except Exception as exc:  # noqa: BLE001 — 收尾失败只告警
                    log.warning("GeneratorExit 收尾失败 (sid=%s): %s", live.sid, exc)
                raise
            finally:
                if live._turn_task is asyncio.current_task():
                    live._turn_task = None
                live._busy = False
                # 轮次输出也算真实活跃：重置「无操作驱逐」计时（页面开着超时不操作
                # 也释放，见 _no_activity_watch）。有连接时重启计时，无连接时无意义。
                live.last_activity = time.monotonic()
                if live.ws_connections:
                    self._start_no_activity_timer(live)
                # 轮次结束后若无 WS 连接，立即开始空闲倒计时：退出页面后的容器
                # 在宽限期（idle_grace_seconds）后自动驱逐释放（归还槽位，方便
                # 其他用户排队进入）；有连接（state 仍 HOT）则无需释放。
                # state 放宽到 HOT|WARM：流式期间不会切到 HOT_STREAMING，detach 与
                # 轮次结束存在时序竞争，只认 WARM 会漏掉「无连接但仍是 HOT」的窗口。
                if not live.ws_connections and live.state in (
                    SessionState.HOT, SessionState.WARM
                ):
                    # 只清后台标记，不 cancel watchdog：若是 watchdog 自己触发
                    # 了 interrupt，此时取消它会把后续 _evict 一起打断，槽位
                    # 不归还。让它醒来后按 busy/ws_connections 条件自行 no-op。
                    live.detached_since = None
                    live.idle_since = time.monotonic()
                    self._start_idle_timer(live)
                # 注：租户 stage-out 钩子已随 tenant 层移除（数据按 login_name
                # 落在本地数据根，无需回桶）。
    
        async def _switch_permission_mode(
            self,
            live: LiveSession,
            mode: str,
            deadline: float,
        ) -> None:
            """静默切换 oh 权限模式：/permissions set 并丢弃回显事件。
    
            oh 会把命令行回显为 transcript_item(role=user)、命令结果回显为
            transcript_item(role=system)；两者都直接丢弃，避免切换配置
            暴露到对话流。切换超时/失败只记录日志，不阻塞用户轮次。
            """
            if live.adapter is None:
                return
            old_mode = live.container_permission_mode
            try:
                await self._submit_oh_line(
                    live, f"/permissions set {mode}", kind="command", track=False
                )
            except Exception as exc:
                log.warning("权限切换提交失败 (sid=%s): %s", live.sid, exc)
                await log_stream.log_event(
                    str(live.sid), "warning",
                    f"[policy] switch {old_mode} -> {mode} failed: {exc}",
                )
                return
            # 必须等待切换命令所在 turn 彻底结束（line_complete）再返回 ——
            # 否则残留帧会被紧随其后的用户文本 turn 消费（见 _drain_command_echo）。
            if not await self._drain_command_echo(live, deadline):
                log.warning(
                    "权限切换超时 (sid=%s, 模式=%s)", live.sid, mode,
                )
                await log_stream.log_event(
                    str(live.sid), "warning",
                    f"[policy] switch {old_mode} -> {mode} echo_timeout",
                )
            else:
                await log_stream.log_event(
                    str(live.sid), "info",
                    f"[policy] switch {old_mode} -> {mode} ok",
                )
    
        def _map_event(self, live: LiveSession, event, turn_index: int) -> dict[str, Any] | None:
            """将 BackendEvent 映射为 WS 帧字典。"""
            t = event.type
            if t == "assistant_delta":
                live._assistant_buf.append(event.message or "")
                return {"type": "delta", "text": event.message or "", "turn_index": turn_index}
            if t == "assistant_complete":
                # 直接以 final delta 推送完整文本。
                # final 帧语义 = 权威全文覆写（前端 replace），与 protocol.py
                # 契约「complete 覆写增量、禁止拼接」一致。
                live._assistant_buf = [event.message or ""]
                return {
                    "type": "delta",
                    "text": event.message or "",
                    "turn_index": turn_index,
                    "final": True,
                }
            if t == "tool_started":
                return {"type": "tool_start", "tool_name": event.tool_name, "tool_input": event.tool_input, "turn_index": turn_index}
            if t == "tool_completed":
                return {"type": "tool_end", "tool_name": event.tool_name, "output": event.output, "is_error": event.is_error, "turn_index": turn_index}
            if t == "todo_update":
                return {"type": "todo", "todo_markdown": event.todo_markdown, "turn_index": turn_index}
            if t == "line_complete":
                return {"type": "turn_complete", "turn_index": turn_index}
            if t == "modal_request":
                modal = event.modal or {}
                # 权限类（kind=permission）的 reason 是 oh 权限引擎给的英文说明，
                # 审批卡片原样渲染 → 在此统一中文化。question（模型自产提问）与
                # edit_diff（无 reason）不动。用**拷贝**而非原地改：modal 是
                # BackendEvent 的引用，改写它会污染事件对象本身。
                # 告警挂这里而不是 _await_approval：full_auto 的 permission 走
                # _auto_approve_modal，根本不进 _await_approval，挂那边会漏整条路径。
                if (modal.get("kind") or "") == "permission" and modal.get("reason"):
                    zh_reason, matched = _oh_permission_reason_zh(modal.get("reason"))
                    if not matched:
                        log.warning(
                            "未识别权限说明 请求=%s 原文=%s",
                            modal.get("request_id"), modal.get("reason"),
                        )
                    modal = {**modal, "reason": zh_reason}
                return {
                    "type": "approval_request",
                    "request_id": modal.get("request_id"),
                    "modal": modal,
                    "turn_index": turn_index,
                }
            if t == "error":
                return {"type": "turn_error", "message": _oh_error_zh(event.message) or "后端错误", "turn_index": turn_index}
            if t == "approval_timeout":
                # _await_approval 超时时注入的合成事件：
                # 使用结构化代码，客户端无需依赖消息文本匹配。
                return {
                    "type": "turn_error",
                    "code": "approval_timeout",
                    "message": event.message or "审批请求超时，已视为拒绝",
                    "turn_index": turn_index,
                }
            if t == "question_auto_answered":
                # 全自动模式下提问等待超时后自动作答（非失败）：通知前端把对应
                # 提问卡片置为已答复并回显自动答案，轮次继续由 oh 侧驱动。
                item = event.item or {}
                return {
                    "type": "question_auto_answered",
                    "request_id": item.get("request_id"),
                    "answer": item.get("answer") or "",
                    "turn_index": turn_index,
                }
            if t == "ready":
                return {"type": "session_ready"}
            # 未知事件：透明透传。
            return {"type": "event", "event": event.model_dump(exclude_none=True), "turn_index": turn_index}
    
        async def _auto_approve_modal(self, live: LiveSession, event: Any) -> None:
            """full_auto 无值守策略下自动批准 modal 请求（不等待用户）。
    
            前端 full_auto 不渲染审批框，若后端在此等待回复将 300s 超时被自动
            拒绝（approval request timed out; treated as rejected）。容器模式
            settings.json 已强制 oh full_auto，但 skill 启动等 modal 确认不受
            permission.mode 控制仍会触发 —— 此处兜底自动放行，避免轮次卡死。
            """
            modal = getattr(event, "modal", None) or {}
            rid = modal.get("request_id")
            adapter = live.adapter
            if not rid or adapter is None:
                return
            try:
                if (modal.get("kind") or "") == "question":
                    # 无人值守无法作答：以「按你推荐的来」自动作答关闭，避免
                    # 轮次卡死（空答案会让模型拿到 "(no response)" 后空转）。
                    await adapter.respond_question(
                        rid, settings.question_auto_answer_text
                    )
                else:
                    await adapter.respond_permission(rid, True, None)
                await log_stream.log_event(
                    str(live.sid), "info",
                    f"[approval] 全自动 自动批准 请求={rid}",
                )
            except Exception:
                log.warning("全自动自动批准失败 (sid=%s 请求=%s)", live.sid, rid)
    
        async def _await_approval(self, live: LiveSession, event) -> None:
            """登记一个待处理的审批；客户端通过 respond_approval 回复。"""
            modal = event.modal or {}
            rid = modal.get("request_id")
            if not rid:
                return
            # 全自动模式下的智能体提问（kind=question）：无值守场景无人可问，
            # 等待上限缩短到 question_auto_answer_seconds，超时不判失败，而是
            # 以 question_auto_answer_text 自动作答让轮次继续（空答案会让模型
            # 拿到 "(no response)" 后空转）。其余情形维持原「超时即拒绝」语义。
            is_question = (modal.get("kind") or "") == "question"
            auto_answer = is_question and live.permission_policy == "full_auto"
            timeout_seconds = (
                settings.question_auto_answer_seconds
                if auto_answer
                else settings.approval_timeout_seconds
            )
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[dict[str, Any]] = loop.create_future()
            live._pending_approvals[rid] = fut
            # 审批超时后自动拒绝。
            async def _timeout():
                try:
                    await asyncio.wait_for(asyncio.shield(fut), timeout=timeout_seconds)
                except asyncio.TimeoutError:
                    if not fut.done():
                        answer = settings.question_auto_answer_text if auto_answer else ""
                        fut.set_result(
                            {
                                "allowed": bool(auto_answer),
                                "reply": None if auto_answer else "reject",
                                "answer": answer,
                            }
                        )
                        live._pending_approvals.pop(rid, None)
                        try:
                            adapter = live.adapter
                            if adapter is not None:
                                # 转发响应，使子进程解除阻塞。
                                if is_question:
                                    await adapter.respond_question(rid, answer)
                                    # 自动作答不是失败：只通知前端卡片回显，不下发
                                    # turn_error（否则轮次被误标失败并提示重试）。
                                    if auto_answer:
                                        await adapter.events.put(
                                            BackendEvent(
                                                type="question_auto_answered",
                                                item={"request_id": rid, "answer": answer},
                                                message="全自动模式下无用户回复，已自动作答",
                                            )
                                        )
                                    else:
                                        await adapter.events.put(
                                            BackendEvent(
                                                type="approval_timeout",
                                                message="审批请求超时，已视为拒绝",
                                            )
                                        )
                                else:
                                    await adapter.respond_permission(rid, False, "reject")
                                    # 向客户端推送结构化的 turn_error 帧
                                    #（code=approval_timeout，在 _map_event 中映射）。
                                    await adapter.events.put(
                                        BackendEvent(
                                            type="approval_timeout",
                                            message="审批请求超时，已视为拒绝",
                                        )
                                    )
                        except Exception:
                            log.warning("审批超时转发失败 (sid=%s)", live.sid)
                except asyncio.CancelledError:
                    # 及时答复（respond_approval 已取消本任务），或会话已拆除 ——
                    # 无需自动拒绝。
                    pass
                finally:
                    live._approval_timeout_tasks.pop(rid, None)
            live._approval_timeout_tasks[rid] = asyncio.create_task(_timeout())
    
        async def respond_approval(
            self, sid: uuid.UUID | str, request_id: str, *, allowed: bool, reply: str | None = None, answer: str | None = None
        ) -> None:
            live = self.get(sid)
            fut = live._pending_approvals.pop(request_id, None)
            # answered in time -> cancel the pending auto-deny timeout task.
            timeout_task = live._approval_timeout_tasks.pop(request_id, None)
            if timeout_task is not None and not timeout_task.done():
                timeout_task.cancel()
            log.info(
                "响应审批(sid=%s 请求=%s 允许=%s 未来=%s 适配器=%s)",
                sid, request_id, allowed, fut is not None, live.adapter is not None,
            )
            # 未挂接后端时 adapter 可能为 None；
            # assert 在 python -O 下会被移除，因此显式检查。
            adapter = live.adapter
            if adapter is None:
                raise SessionNotFound(sid)
            modal_kind = None
            # fut 为 None：该 request_id 不存在，或已被审批超时任务接管（超时
            # 任务会先 pop 再向子进程发送 reject）。此时若继续转发，同一
            # request_id 会收到两条互相矛盾的响应（先 reject 后 approve），
            # 子进程行为不确定且前端卡片显示与实际不符 —— 直接忽略迟到回帧。
            if fut is None:
                log.info(
                    "忽略迟到的审批回帧(sid=%s 请求=%s)：已超时或不存在",
                    sid, request_id,
                )
                await log_stream.log_event(
                    str(live.sid), "info",
                    f"[approval] ignored late reply rid={request_id}",
                )
                return
            if not fut.done():
                fut.set_result({"allowed": allowed, "reply": reply, "answer": answer})
            extra = (
                f" answer={_clip_text(answer, 200)}"
                if answer is not None
                else (f" reply={reply}" if reply else "")
            )
            await log_stream.log_event(
                str(live.sid), "info",
                f"[approval] user reply rid={request_id} allowed={allowed}{extra}",
            )
            # 转发给子进程。
            if answer is not None:
                await adapter.respond_question(request_id, answer)
            else:
                await adapter.respond_permission(request_id, allowed, reply)
    
        async def interrupt(self, sid: uuid.UUID | str) -> None:
            """中断当前活跃的对话轮次。"""
            live = self.get(sid)
            adapter = live.adapter
            if adapter is None:
                raise SessionNotFound(sid)
            # 守卫：仅当存在「正在运行」的轮次时才走向中断。轮次已终态化（COMPLETED/
            # FAILED/INTERRUPTED，_finalize_turn 后会清空 _current_turn）时不应再
            # 覆盖——否则会把已完成的轮次误标成 INTERRUPTED 并写出伪恢复上下文，
            # 重连时被当成「中断恢复」注入，agent 据此当成新任务重做。
            turn = live._current_turn
            if turn is None or turn.status is not TurnStatus.RUNNING:
                live._interrupting = False
                live._interrupt_reset_pending = False
                await log_stream.log_event(
                    str(live.sid), "info",
                    f"[interrupt] 跳过：当前无运行中的轮次（status="
                    f"{getattr(turn, 'status', None)}），不写入中断上下文",
                )
                return
            # 先置中断意向：stream_turn 事件泵与 interrupt() 并发执行，置位
            # 后事件泵在 line_complete/EOF 分支会改以 INTERRUPTED 终态化本轮
            # （而非 COMPLETED/FAILED），保证 recovered_context 写入。
            live._interrupting = True
            await adapter.interrupt()
            # 被中断的 oh 进程运行时内存含未闭合的 assistant tool_calls，直接继续
            # 会触发 LLM API 400。标记以便下次提交前重建进程丢弃该脏状态。
            live._interrupt_reset_pending = True
            # 把当前活跃轮次定格为 INTERRUPTED 并落库 recovered_context，
            # 否则中断轮次会被后续 cancel/EOF 错误地标成 FAILED/COMPLETED，
            # 导致 recovered_context 永不写入、恢复会话时丢失上下文。
            # （事件泵并发抢先终态化的边界由 _finalize_interrupted_turn 的
            # CAS 裁决处理：DB 行已是终态就让位，绝不把已完成伪造成中断。）
            await self._finalize_interrupted_turn(live)
    
        async def _finalize_interrupted_turn(self, live: LiveSession) -> None:
            """中断收尾：按 CAS 裁决把轮次迁移到终态，绝不覆盖已完成的终态。

            中断时 oh 取消当前轮次，但 adapter 的 cancel/EOF 可能把它标成
            FAILED/COMPLETED；因此 interrupt 成功后要主动定格本轮。并发安全
            不再靠“强制覆盖 DB 行”——那会把已经 COMPLETED 的轮次伪造成
            INTERRUPTED 并写出伪恢复上下文。改为三态裁决：

            - DB 行已终态 → skip（保留另一路结果，不写伪恢复上下文）；
            - DB 行 RUNNING、内存也 RUNNING → overwrite 为 INTERRUPTED；
            - DB 行 RUNNING、内存已终态 → reconcile 回写内存终态
              （修复 _finalize_turn 设值后 commit 失败导致的 RUNNING 残留）。

            所有写入都是 ``WHERE status='running'`` 的条件更新（CAS）：
            rowcount=1 的一方才是第一个终态写入者，负责产物登记、
            ``_turn_index`` 前进与 ``_turn_finalized``；rowcount=0 直接让位。
            每轮终态化恰好前进一次索引，由 CAS 胜出者执行，后到者不得执行。
            """
            turn = live._current_turn
            if turn is None:
                return
            try:
                from app import db as _db  # 延迟导入避免循环依赖

                async with _db.SessionLocal() as s:
                    db_turn = await s.get(ConversationTurn, turn.id)
                    if db_turn is None:
                        return
                    action = decide_interrupted_finalize_action(
                        turn.status, db_turn.status, turn.finished_at
                    )
                    if action == "skip":
                        # 另一路已把本轮写成终态：中断意图已被满足（或已无
                        # 可中断内容），清掉意向，避免后续 line_complete 再
                        # 把已完成轮次拖回 INTERRUPTED。
                        live._interrupting = False
                        if db_turn.status is not TurnStatus.INTERRUPTED:
                            live._interrupt_reset_pending = False
                        await log_stream.log_event(
                            str(live.sid), "info",
                            f"[turn] 跳过中断覆盖 reason=db_terminal "
                            f"轮次={turn.turn_index} db_status={db_turn.status.value} "
                            f"memory_status={turn.status.value} "
                            f"finished_at={db_turn.finished_at} rowcount=0",
                        )
                        return
                    overwrite = action == "overwrite"
                    target_status = TurnStatus.INTERRUPTED if overwrite else turn.status
                    finished_at = (
                        datetime.now(timezone.utc)
                        if overwrite or turn.finished_at is None
                        else turn.finished_at
                    )
                    assistant_text = (
                        "".join(live._assistant_buf) or None
                        if overwrite or turn.assistant_text is None
                        else turn.assistant_text
                    )
                    tool_events = (
                        self._tool_events_json(live)
                        if overwrite or turn.tool_events is None
                        else turn.tool_events
                    )
                    result = await s.execute(
                        update(ConversationTurn)
                        .where(
                            ConversationTurn.id == turn.id,
                            ConversationTurn.status == TurnStatus.RUNNING,
                        )
                        .values(
                            status=target_status,
                            error_message=None if overwrite else turn.error_message,
                            assistant_text=assistant_text,
                            tool_events=tool_events,
                            finished_at=finished_at,
                        )
                    )
                    if result.rowcount == 0:
                        # 等行锁期间另一路抢先完成了 RUNNING → 终态迁移：让位。
                        await s.refresh(db_turn)
                        live._interrupting = False
                        if db_turn.status is not TurnStatus.INTERRUPTED:
                            live._interrupt_reset_pending = False
                        await log_stream.log_event(
                            str(live.sid), "info",
                            f"[turn] 跳过中断覆盖 reason=cas_lost "
                            f"轮次={turn.turn_index} db_status={db_turn.status.value} "
                            f"memory_status={turn.status.value} "
                            f"finished_at={db_turn.finished_at} rowcount=0",
                        )
                        return
                    await s.refresh(db_turn)
                    # 中断先赢时产物同样必须登记（否则已有 HTML 的轮次会丢
                    # 下载入口）；内存或 DB 任一已登记过则不重复上传。
                    has_artifact = False
                    if target_status in (
                        TurnStatus.COMPLETED, TurnStatus.INTERRUPTED, TurnStatus.FAILED
                    ):
                        if not (db_turn.artifacts or turn.artifacts):
                            has_artifact = await self._register_artifacts(live, db_turn, s)
                            await self._prune_artifact_turns(live, s)
                        else:
                            has_artifact = True
                    await s.commit()
                    if live.detached_since is not None:
                        await log_stream.log_event(
                            str(live.sid), "info",
                            "[lifecycle] detached turn reached terminal state in background "
                            f"(turn={turn.turn_index}, status={target_status.value})",
                        )
                    # 本轮由 CAS 胜出：产物登记 + 索引前进 + 终态标记都在
                    # 本事务内完成，且只做一次。
                    live._turn_index += 1
                    live._turn_finalized = True
                    live._interrupting = False
                    live._interrupt_reset_pending = target_status is TurnStatus.INTERRUPTED
                    await log_stream.log_event(
                        str(live.sid), "info",
                        f"[turn] {'覆盖为中断' if overwrite else '回写轮次终态'} "
                        f"轮次={turn.turn_index} target={target_status.value} "
                        f"finished_at={finished_at} rowcount=1 "
                        f"has_artifact={has_artifact}",
                    )
                    if live._current_turn is turn:
                        live._current_turn = None
            except Exception as exc:
                log.warning("中断轮次终态化失败 (sid=%s): %s", live.sid, exc)
    
        async def _release_warm_pool_if_needed(self, live: LiveSession) -> None:
            """若该会话使用了预暖池容器，将其释放回池中。
    
            将工作区保存到 MinIO、停止 oh、重置容器。可安全多次调用
            —— 预暖池会追踪槽位状态。槽位索引登记在 ``live.warm_pool_index``
            （spawn 时从 backend 拷贝），不依赖 ``live.process`` ——
            进程拆除（置 None）后仍能归还容器，避免池槽位泄漏。
            """
            warm_idx = live.warm_pool_index
            if warm_idx is None:
                return
            # 容器归还前解绑日志容器标识（幂等；重新 spawn 时会绑定新容器）
            log_stream.unbind_container(str(live.sid))
            try:
                await self.pool.release_warm_pool(
                    str(live.sid), warm_idx
                )  # type: ignore[attr-defined]
            except Exception as exc:
                log.warning("释放预暖池槽位 %s 失败: %s", warm_idx, exc)
            finally:
                # 无论成功与否都清除登记，避免重复归还（release_warm_pool
                # 内部 _free_slot 幂等，但容器侧 /deactivate 应只调用一次）。
                live.warm_pool_index = None
    
        async def _handle_crash(self, live: LiveSession) -> None:
            """意外的 stdout EOF：使当前轮次失败，并切换到 COLD。"""
            # 崩溃诊断：尽力读取退出码 + 记录本轮最后输出尾部，
            # 落盘会话日志并实时推送给前端（log 帧）。
            exit_code: int | None = None
            if live.process is not None:
                try:
                    exit_code = await live.process.wait(timeout=1.0)
                except Exception:  # noqa: BLE001 — best-effort
                    pass
            tail = "\n".join(live._turn_stdout[-20:]) or "(无输出)"
            await log_stream.log_event(
                str(live.sid), "error",
                f"[crash] 后端意外退出 (退出码={exit_code}); 崩溃前最后输出:\n{tail}",
            )
            log.warning("session %s backend crashed -> COLD (exit=%s)", live.sid, exit_code)
            if live.state in (SessionState.HOT, SessionState.WARM):
                live.state = SessionState.FAILED
                try:
                    live.state = transition(live.state, SessionState.COLD)
                except IllegalTransition:
                    live.state = SessionState.COLD
                SESSIONS_LIVE.dec()
                # 释放的槽位唤醒池队列头部。
                await self.pool.release(live.sid)
                # DB 状态先于容器归还落地（与 supervisor._evict 同序）：前端
                # 「切走即释放」以服务端自报非 live 作为「槽位已归还」的放行
                # 判据，崩溃收尾时容器归档可能较慢，不能让它拖着切换等待。
                await self._persist_status(live.sid, SessionStatus.COLD)
                await self._release_warm_pool_if_needed(live)
            # 关闭 backend 桥接资源（warm pool 模式下为容器 WS + ClientSession）：
            # _cancel_helpers 只停 adapter 读取任务，不关闭 backend —— ClientSession
            # 泄漏到 GC 时才报警告 "Unclosed client session"。shutdown 幂等，
            # 进程/桥接已死时安全返回。
            if live.process is not None:
                try:
                    await live.process.shutdown(grace=0)
                except Exception:  # noqa: BLE001 — best-effort
                    pass
            await self._cancel_helpers(live)
            # 残留帧必须清空（见 _discard_pending_events）：会话已转 COLD，
            # 下一次提交将重注水，队列需从干净状态开始。
            dropped = _discard_pending_events(live)
            if dropped:
                await log_stream.log_event(
                    str(live.sid), "warning",
                    f"[crash] 丢弃残留事件 {dropped} 条（崩溃/超时收尾）",
                )
    
        @staticmethod
        def _tool_events_json(live: LiveSession) -> str | None:
            """把本轮累积的工具事件序列化为 ``ConversationTurn.tool_events`` 列。

            只取 role=tool 的事件（user 诉求已在 prompt 列，不重复存储）；
            纯问答轮次（无工具调用）返回 None。内容已含裁剪与 omitted 占位
            （累积时由 ``append_turn_event`` 收敛单轮体积硬上界）。
            """
            events = [e for e in live._turn_events if e.get("role") == "tool"]
            if not events:
                return None
            try:
                return json.dumps(events, ensure_ascii=False)
            except Exception as exc:
                log.warning("工具事件序列化失败 (sid=%s): %s", live.sid, exc)
                return None

        @staticmethod
        def _note_model_error_event(live: LiveSession, message: str | None) -> None:
            """本轮无任何输出就因模型侧错误收尾时，补一条占位事件。

            _tool_events_json 只取 role=tool 的事件；纯问答轮次（首字节未输出就报错、
            无工具调用）会落库 None，导致 _load_recovery_context 因「无事件」跳过
            本轮、下次提交接不上上下文。占位事件同时作为历史回显里「本轮被模型
            错误打断」的标记（kind=model_error）。
            """
            if any(e.get("role") == "tool" for e in live._turn_events):
                return
            if "".join(live._assistant_buf).strip():
                return
            if live._turn_events and live._turn_events[-1].get("kind") == "model_error":
                # 同一轮多个 error 事件只留一条占位（重复追加会把叙述里的
                # 「未返回结果」行刷成一串）。
                return
            append_turn_event(
                live,
                {
                    "role": "tool",
                    "kind": "model_error",
                    "tool": "",
                    "is_error": True,
                    "output": _clip_text(message or EMPTY_REPLY_LABEL, 300),
                },
            )

        async def _finalize_turn(
            self,
            live: LiveSession,
            turn: ConversationTurn,
            db: AsyncSession,
            status: TurnStatus,
            error: str | None,
        ) -> FinalizeTurnResult:
            """CAS 持久化轮次终态 + 登记产物（best-effort）。

            终态只能从 RUNNING 迁移一次：写入是
            ``UPDATE ... WHERE id=:id AND status='running'`` 的条件更新。
            rowcount=1 才是本轮的终态写入者，负责产物登记、``_turn_index``
            前进与 ``_turn_finalized``；rowcount=0（另一路已抢先，含
            ``_finalize_interrupted_turn``）只读不写，并返回 DB 实际终态，
            供事件泵生成与 DB 一致的终态帧。

            绝不先给 ORM ``turn`` 赋状态再执行条件更新——SQLAlchemy 的
            autoflush 会抢先把无条件的 ``UPDATE ... SET status=...`` 发出去，
            正好把 CAS 变成“先覆盖再让位”。
            """
            if live._turn_finalized or live._turn_finalizing:
                # 另一路（含中断收尾）已经完成/正在完成终态迁移：让位，
                # 只刷新出实际终态给调用方。refresh 失败时退回内存状态，
                # 至少不会把未提交的 target 当成事实广播给前端。
                try:
                    await db.refresh(turn)
                except Exception:
                    pass
                await log_stream.log_event(
                    str(live.sid), "info",
                    f"[turn] 终态写入让位 reason=already_finalizing "
                    f"轮次={turn.turn_index} target={status.value} "
                    f"actual={turn.status.value} rowcount=0",
                )
                return FinalizeTurnResult(False, turn.status, 0)
            live._turn_finalizing = True
            try:
                result = await db.execute(
                    update(ConversationTurn)
                    .where(
                        ConversationTurn.id == turn.id,
                        ConversationTurn.status == TurnStatus.RUNNING,
                    )
                    .values(
                        status=status,
                        error_message=error,
                        assistant_text="".join(live._assistant_buf) or None,
                        finished_at=datetime.now(timezone.utc),
                        # 工具过程明细落列（所有终态）——历史回显与恢复叙述的
                        # 统一数据源；恢复叙述由 _load_recovery_context 实时拼装。
                        tool_events=self._tool_events_json(live),
                    )
                )
                if result.rowcount == 0:
                    # 等行锁期间另一路抢先完成了迁移：重取实际终态后让位。
                    await db.refresh(turn)
                    await log_stream.log_event(
                        str(live.sid), "info",
                        f"[turn] 终态写入让位 reason=cas_lost "
                        f"轮次={turn.turn_index} target={status.value} "
                        f"actual={turn.status.value} rowcount=0",
                    )
                    return FinalizeTurnResult(False, turn.status, 0)
                # CAS 后 ORM 实例已过期，refresh 回权威行（_register_artifacts
                # 要读 started_at 等字段）。
                await db.refresh(turn)
                has_artifact = False
                if status in (TurnStatus.COMPLETED, TurnStatus.INTERRUPTED, TurnStatus.FAILED):
                    # FAILED 也登记产物：崩溃可能发生在文件已写入之后，
                    # 此时产物仍应保存并推送预览。
                    has_artifact = await self._register_artifacts(live, turn, db)
                    # 按技能保留策略裁剪超额的旧轮次产物（页面设计 10 轮、视频 1 轮等）
                    await self._prune_artifact_turns(live, db)
                await db.commit()
                # 后台运行的可观测性：无连接期间进入终态时留一条生命周期日志，
                # 便于区分「后台正常跑完」与「被上限中断」以及排查槽位回收时点。
                if live.detached_since is not None:
                    await log_stream.log_event(
                        str(live.sid), "info",
                        "[lifecycle] detached turn reached terminal state in background "
                        f"(turn={turn.turn_index}, status={status.value})",
                    )
                # 每个 CAS 胜出的终态轮次消耗其索引：轮次开始时提交的 RUNNING 行
                # 占用 ``turn_index``（uq_turns_conv_idx），因此 FAILED/
                # TIMED_OUT/INTERRUPTED 轮次也必须推进。放在 commit 之后：
                # commit 失败时索引不前进，允许后续重试；后到者永远不再叠加。
                live._turn_index += 1
                live._turn_finalized = True
                return FinalizeTurnResult(has_artifact, status, result.rowcount)
            except Exception as exc:
                log.warning("轮次终态化失败 (sid=%s): %s", live.sid, exc)
                try:
                    await db.rollback()
                except Exception:
                    pass
                try:
                    await db.refresh(turn)
                    actual = turn.status
                except Exception:
                    actual = status
                return FinalizeTurnResult(False, actual, 0)
            finally:
                # 终态后清空当前轮次指针：避免「已完成轮次」仍挂在 live._current_turn
                # 上，导致后续重连/误触发 interrupt() 把已 COMPLETED 的轮次覆盖成
                # INTERRUPTED 并写出伪恢复上下文（见 interrupt 的 RUNNING 守卫）。
                if live._current_turn is turn:
                    live._current_turn = None
                live._turn_finalizing = False
    
