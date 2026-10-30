"""模型空回复/异常容错（nudge 催答 + INTERRUPTED/占位事件接回上下文）的回归测试。

覆盖点：
- ``_is_empty_reply`` / ``_retriable_model_error_kind``：识别 oh 英文原文与已翻译
  中文 label（大小写/前后文无关），并区分类别；不可重试错误（401/403/模型不存在
  /网络类）必须返回 None，否则用户要白等一整轮催答预算；
- ``_retrying_message``：重试进行中提示的文案与「第 N/上限 次」计数；
- ``_oh_error_zh``：空回复原文经特征匹配映射为 ``EMPTY_REPLY_LABEL``；
- 终态文案常量：催答耗尽后统一为「模型异常，已自动重试 N 次仍未响应，请稍后重试」，
  旧的空回复专用终态文案与静态终态常量均已删除；
- ``TurnHandler._note_model_error_event``：纯问答轮次（无工具、无 assistant 文本）
  补一条 ``kind=model_error`` 占位事件；有工具事件 / 有回答 / 末尾已是占位时跳过；
- ``_tool_context_lines``：占位事件复述成「本轮未收到模型回复」而非「已发起的调用」；
- ``_load_recovery_context``（真实 PostgreSQL）：FAILED 轮次仅凭 model_error 占位
  （tool_events 非空、无任何真实工具）也能被查到并拼出续接叙述 —— 这是「纯问答
  轮次被模型侧错误打断后，下次提交仍能接回上下文」的关键保证。

空回复自动催答的状态机（stream_turn 内的 error 分支 → submit_line(EMPTY_REPLY_NUDGE)
→ 二次仍空落终态）嵌在事件泵里，依赖完整 supervisor（pool / rehydrate / db），
不适合单元级驱动；其判定支路（_retriable_model_error_kind / _is_empty_reply /
占位写入 / 恢复接回）已由上述用例逐段覆盖。现在可催答的除了空回复还多了一类
model_error（同类「模型没吐字」的兜底异常），判定支路同样由这些用例覆盖。
"""

from __future__ import annotations

import uuid
from pathlib import Path

from app.config import settings
from app.db.models import (
    Conversation,
    ConversationTurn,
    SessionStatus,
    SessionType,
    TurnStatus,
)
from app.session.live_session import LiveSession
from app.session.recovery_context import (
    _build_recovered_context,
    _load_recovery_context,
    _tool_context_lines,
)
from app.session.turn import (
    EMPTY_REPLY_LABEL,
    MODEL_ERROR_LABEL,
    RESUME_EXHAUSTED_MSG,
    RESUME_RETRY_HINT,
    TurnHandler,
    _OH_UNEXPECTED_BACKEND_ERROR_ZH,
    _is_empty_reply,
    _oh_error_zh,
    _retriable_model_error_kind,
    _retry_exhausted_hint,
    _retrying_message,
)

# oh engine/query.py is_effectively_empty 分支的英文原文（精确匹配命中不了后半句）
_OH_EMPTY_RAW = (
    "Model returned an empty assistant message. "
    "The turn was ignored to keep the session healthy."
)


def _live() -> LiveSession:
    return LiveSession(
        sid=uuid.uuid4(),
        login_name="tester",
        cwd=Path("/tmp"),
        session_id="sess-1",
        session_type="design-workspace",
        permission_policy="default",
        extra_args=[],
        epoch=1,
    )


# ── 空回复识别 ──────────────────────────────────────────────────────


def test_is_empty_reply_matches_english_raw_and_chinese() -> None:
    assert _is_empty_reply(_OH_EMPTY_RAW) is True
    assert _is_empty_reply(EMPTY_REPLY_LABEL) is True
    assert _is_empty_reply("EMPTY ASSISTANT MESSAGE") is True


def test_is_empty_reply_rejects_other_errors() -> None:
    assert _is_empty_reply("API error: Error code: 403 - AccessDenied.Unpurchased") is False
    assert _is_empty_reply("模型不存在，请尝试切换其它可用模型") is False
    assert _is_empty_reply("") is False
    assert _is_empty_reply(None) is False


def test_oh_error_zh_maps_empty_reply_to_label() -> None:
    assert _oh_error_zh(_OH_EMPTY_RAW) == EMPTY_REPLY_LABEL


def test_oh_error_zh_maps_backend_catchall_and_not_empty_reply() -> None:
    """oh _run_active_request 兜底 catch-all 的通用错误：不是空回复，但属可催答的
    模型侧异常；中文文案与 MODEL_ERROR_LABEL 同词表（已翻译文本要参与催答判定）。"""
    msg = "Unexpected backend error while processing the turn."
    assert _is_empty_reply(msg) is False
    assert _retriable_model_error_kind(msg) == "model_error"
    zh = _oh_error_zh(msg)
    assert zh == f"{MODEL_ERROR_LABEL}，请重新发送或尝试切换其它可用模型"
    # 翻译后的中文仍能二次判定（事件泵对 raw 与 zh 都试）
    assert _retriable_model_error_kind(zh) == "model_error"


# ── 可催答错误分类 ────────────────────────────────────────────


def test_retriable_kind_matches_empty_reply_both_languages() -> None:
    assert _retriable_model_error_kind(_OH_EMPTY_RAW) == "empty_reply"
    assert _retriable_model_error_kind(EMPTY_REPLY_LABEL) == "empty_reply"
    assert _retriable_model_error_kind("EMPTY ASSISTANT MESSAGE") == "empty_reply"


def test_retriable_kind_matches_model_error_family() -> None:
    # 这两条在当前部署镜像的 oh 构建里不会以 error 事件浮出，属防御性登记
    assert (
        _retriable_model_error_kind(
            "Model stream finished without a final message"
        )
        == "model_error"
    )
    assert _retriable_model_error_kind(_OH_UNEXPECTED_BACKEND_ERROR_ZH) == "model_error"


def test_retriable_kind_rejects_non_retriable_errors() -> None:
    """重试必然同样失败的错误不得进催答（否则用户白等一整轮预算）。"""
    for msg in (
        "API error: Error code: 403 - AccessDenied.Unpurchased",
        "API error: Error code: 401 - Unauthorized",
        "模型未开通（403），请尝试切换其它可用模型",
        "模型不存在，请尝试切换其它可用模型",
        "Network error: Connection error. Check your internet connection",
        "模型响应失败，请尝试切换其它可用模型",
        "Session is busy",
        "Invalid request: 1 validation error for FrontendRequest",
        "Unknown request type: list_sessions",
        "",
        None,
    ):
        assert _retriable_model_error_kind(msg) is None, msg


def test_retriable_kind_uses_full_sentence_marker() -> None:
    """已翻译文本的催答判据只用**整句**，不用「模型异常」四个连续字。

    这四个字是面向用户的高频词头（终态「模型异常，已自动重试 2 次…」、通用
    兜底「模型异常，请稍后重试或切换其它模型」都含它），拿它当判据会把不可重试
    的错误误扫进催答表，让用户白等一整轮预算。
    """
    for text in (
        MODEL_ERROR_LABEL,                                  # 裸标签不再算判据
        _retry_exhausted_hint(2),                            # 终态句
        "模型异常，请稍后重试或切换其它模型",            # 通用异常兜底
        "模型响应异常，请重试",
    ):
        assert _retriable_model_error_kind(text) is None, text
    # 真正的判据：oh catch-all 错误的完整中文翻译
    assert _retriable_model_error_kind(_OH_UNEXPECTED_BACKEND_ERROR_ZH) == "model_error"


def test_retrying_message_carries_attempt_and_limit() -> None:
    assert (
        _retrying_message("empty_reply", 1, settings.empty_reply_retry_limit)
        == f"模型未返回内容（空回复），正在重试（第 1/{settings.empty_reply_retry_limit} 次）…"
    )
    assert _retrying_message("model_error", 2, 2) == "模型异常，正在重试（第 2/2 次）…"


def test_exhausted_hint_counts_retries() -> None:
    """催答耗尽终态：带「已自动重试 N 次」计数，与「一次都没重试」的兜底句拉开差别。"""
    assert (
        _retry_exhausted_hint(2)
        == "模型异常，已自动重试 2 次仍未响应，请稍后重试"
    )
    # 旧常量已删除（终态不再是静态文案）
    import app.session.turn as turn_module

    assert not hasattr(turn_module, "EMPTY_REPLY_HINT")
    assert not hasattr(turn_module, "MODEL_RETRY_EXHAUSTED_HINT")


# ── 占位事件写入 ────────────────────────────────────────────────────


def test_note_model_error_event_pure_chat_adds_placeholder() -> None:
    live = _live()
    live._turn_events = [{"role": "user", "text": "帮我写个首页"}]
    TurnHandler._note_model_error_event(live, EMPTY_REPLY_LABEL)
    kinds = [e.get("kind") for e in live._turn_events]
    assert "model_error" in kinds
    placeholder = live._turn_events[-1]
    assert placeholder["role"] == "tool"
    assert placeholder["is_error"] is True


def test_note_model_error_event_skips_when_tool_present() -> None:
    live = _live()
    live._turn_events = [
        {"role": "user", "text": "帮我写个首页"},
        {"role": "tool", "kind": "call", "tool": "write_file", "input": {"path": "a.html"}},
    ]
    TurnHandler._note_model_error_event(live, EMPTY_REPLY_LABEL)
    assert all(e.get("kind") != "model_error" for e in live._turn_events)


def test_note_model_error_event_skips_when_assistant_text() -> None:
    live = _live()
    live._turn_events = [{"role": "user", "text": "帮我写个首页"}]
    live._assistant_buf = ["这是回答内容"]
    TurnHandler._note_model_error_event(live, EMPTY_REPLY_LABEL)
    assert all(e.get("kind") != "model_error" for e in live._turn_events)


def test_note_model_error_event_dedups_trailing_placeholder() -> None:
    live = _live()
    live._turn_events = [{"role": "user", "text": "帮我写个首页"}]
    TurnHandler._note_model_error_event(live, EMPTY_REPLY_LABEL)
    TurnHandler._note_model_error_event(live, EMPTY_REPLY_LABEL)
    count = sum(1 for e in live._turn_events if e.get("kind") == "model_error")
    assert count == 1


# ── 恢复叙述 ────────────────────────────────────────────────────────


def test_tool_context_lines_describes_placeholder_as_no_reply() -> None:
    events = [
        {"role": "user", "text": "帮我写个首页"},
        {"role": "tool", "kind": "model_error", "tool": "", "is_error": True,
         "output": EMPTY_REPLY_LABEL},
    ]
    lines = _tool_context_lines(events)
    joined = "\n".join(lines)
    assert "未收到模型回复" in joined
    # 不能被误报成「已发起但未返回结果」的工具调用
    assert "已发起" not in joined


def test_build_recovered_context_includes_placeholder_narration() -> None:
    events = [
        {"role": "user", "text": "帮我写个首页"},
        {"role": "tool", "kind": "model_error", "tool": "", "is_error": True,
         "output": EMPTY_REPLY_LABEL},
    ]
    narration = _build_recovered_context(events, None, False)
    assert narration is not None
    assert "用户诉求" in narration
    assert "未收到模型回复" in narration


async def test_load_recovery_context_pure_chat_failed_turn(db_session) -> None:
    """纯问答轮次仅凭 model_error 占位（无任何真实工具）也能接回上下文。"""
    conv = Conversation(
        id=uuid.uuid4(),
        session_type=SessionType.DESIGN_TASTE_FRONTEND,
        status=SessionStatus.LIVE,
        login_name="tester",
    )
    db_session.add(conv)
    await db_session.flush()

    tool_events = (
        '[{"role":"tool","kind":"model_error","tool":"","is_error":true,'
        f'"output":"{EMPTY_REPLY_LABEL}"}}]'
    )
    db_session.add(
        ConversationTurn(
            id=uuid.uuid4(),
            conversation_id=conv.id,
            turn_index=0,
            prompt="帮我写个首页",
            status=TurnStatus.FAILED,
            tool_events=tool_events,
        )
    )
    await db_session.commit()

    live = _live()
    live.sid = conv.id

    result = await _load_recovery_context(live, db_session)
    assert result is not None
    interrupt_turn, narration = result
    assert interrupt_turn == 0
    assert "帮我写个首页" in narration
    assert "未收到模型回复" in narration


# ── 配置开关存在性 ──────────────────────────────────────────────────


def test_empty_reply_retry_config_defaults() -> None:
    # 默认额度已提到 2（读声明默认值，不受 compose 经环境变量覆盖的影响）
    assert type(settings).model_fields["empty_reply_retry_limit"].default == 2
    assert settings.empty_reply_retry_limit >= 0
    assert settings.empty_reply_retry_timeout_seconds > 0
    # 单行 line_complete 排空上限（空回复催答前先收尾失败行）
    assert type(settings).model_fields["line_complete_drain_seconds"].default == 15
    assert settings.line_complete_drain_seconds > 0


# ── 重建失败升级：引导开新会话 ──────────────────────────────────


def test_resume_exhaustion_messages_guide_new_session() -> None:
    """重建失败升级文案均明确引导「开启新会话」，避免只说重连导致死循环。"""
    assert "开启新会话" in RESUME_EXHAUSTED_MSG
    assert "开启新会话" in RESUME_RETRY_HINT


def test_live_session_resume_failures_counter_starts_at_zero() -> None:
    assert _live()._resume_failures == 0


def test_resume_failure_limit_config() -> None:
    assert settings.resume_failure_limit >= 1
