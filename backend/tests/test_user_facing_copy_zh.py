"""用户可见英文文案中文化的回归测试。

背景：界面曾出现整段英文（如 "Model returned an empty assistant message…"、
"API error: Error code: 429 - {…}"、审批卡片里 oh 权限引擎的英文说明）。根因是
``_oh_error_zh`` 未命中特征表时**原样透传英文**，以及 ``approval_request`` 帧把
``modal.reason`` 整包透传。本文件锁住两件事：

1. **任何** error 原文与权限说明经平台后都得到中文（不再漏英文）；
2. 特征表顺序即优先级 —— 具体语义串必须遮蔽通用状态码串（「遮蔽回归」）。

同时锁一条跨方案约束：未知错误的兜底句不得包含「模型异常」四个连续字，否则会
被 _RETRIABLE_MODEL_ERRORS 误判成可催答，让 404/网络类错误白等一整轮催答预算。

映射表本体是纯函数，事件泵（stream_turn）不在此驱动；_map_event 只覆盖
modal_request 分支（self 未使用，可直接以 None 传入）。
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path

from app.core.protocol import BackendEvent
from app.session.live_session import LiveSession
from app.session.turn import (
    EMPTY_REPLY_LABEL,
    _OH_UNEXPECTED_BACKEND_ERROR_ZH,
    _retry_exhausted_hint,
    TurnHandler,
    _extract_status_code,
    _oh_error_zh,
    _oh_permission_reason_zh,
    _retriable_model_error_kind,
)

# 中文文案里允许出现的英文/数字（HTTP 码、状态码），除此之外不得有英文单词。
_ENGLISH_WORDS_RE = re.compile(
    r"(error|denied|request|permission|assistant|unauthorized|invalid|"
    r"incorrect|timed|timeout|failed|network|context|length|model|tool|"
    r"mutating|plan|mode|auto|only|blocked|requires|confirm|credential|path)",
    re.IGNORECASE,
)


def _assert_chinese(text: str | None) -> str:
    """断言文案是给用户看的中文：不含英文单词（HTTP/码号除外）。"""
    assert text is not None and text.strip(), "文案为空，用户看不到任何提示"
    assert not _ENGLISH_WORDS_RE.search(text), f"漏英文: {text!r}"
    return text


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


# ── 错误文案：新增特征串 ──────────────────────────────────────────

def test_new_error_markers_map_to_chinese() -> None:
    cases = {
        "API error: Error code: 400 - {'error': {'message': 'This model's "
        "maximum context length is 32768 tokens'}}": "上下文上限",
        "API error: Error code: 400 - {'error': {'type': "
        "'context_length_exceeded'}}": "上下文上限",
        "API error: Error code: 429 - {'error': {'message': "
        "'Rate limit reached for requests'}}": "429",
        "API error: Error code: 503 - Service Unavailable: too many requests": "429",
        "API error: {'error': {'type': 'overloaded_error'}}": "过载",
        "API error: Error code: 401 - {'error': {'message': "
        "'Incorrect API key provided'}}": "切换其它可用模型",
    }
    for raw, expect_fragment in cases.items():
        text = _assert_chinese(_oh_error_zh(raw))
        assert expect_fragment in text, f"{raw!r} 落到 {text!r}"


def test_unknown_errors_never_leak_english() -> None:
    """未识别的英文原文一律给中文兜底 —— 这是本方案的核心断言。"""
    raw_samples = (
        "Session is busy",
        "Invalid request: 1 validation error for FrontendRequest line: field required",
        "Unknown request type: list_sessions",
        "API error: Connection refused by proxy",
        "Model stream finished without a final message",
        "Unexpected SSL certificate verify failed",
        "Provider returned an empty choices array",
        "HTTP/2 stream 1 was reset",
        "Read timed out after 300 seconds",
    )
    for raw in raw_samples:
        text = _assert_chinese(_oh_error_zh(raw))
        # 带码/无码两种兜底都要有下一步动作，不能只描述现象
        assert "重试" in text or "切换" in text or "新会话" in text, text


def test_empty_reply_label_still_first_in_table() -> None:
    """空回复必须仍排在最前：催答分类依赖原文先命中，且文案不能被兜底吞掉。"""
    raw = (
        "Model returned an empty assistant message. "
        "The turn was ignored to keep the session healthy."
    )
    assert _oh_error_zh(raw) == EMPTY_REPLY_LABEL
    assert _retriable_model_error_kind(raw) == "empty_reply"


# ── 遮蔽回归：表内顺序即优先级 ────────────────────────────────────

def test_status_code_shadowing() -> None:
    """带码 401 不能被无码 unauthorized 抢先；密钥串比通用 401 更具体。

    鉴权类文案的行动建议已统一为「尝试切换其它可用模型」（B-3 已定），因此
    三条之间的区分点是**带不带码号**，而不是找谁。
    """
    assert "（401）" in _oh_error_zh("API error: Error code: 401 - Unauthorized")
    # 没带码的鉴权串：统一鉴权文案，不含码号
    assert _oh_error_zh("API error: Unauthorized") == "模型鉴权失败，请尝试切换其它可用模型"
    # 密钥原文优先于通用 401（命中更具体的条目）
    assert _oh_error_zh(
        "API error: Error code: 401 - {'error': {'message': "
        "'Incorrect API key provided'}}"
    ) == "模型鉴权失败，请尝试切换其它可用模型"
    # 所有鉴权类文案的建议动作已统一
    for raw in (
        "API error: Error code: 401 - Unauthorized",
        "API error: Unauthorized",
        "API error: Incorrect API key provided",
    ):
        assert "尝试切换其它可用模型" in _oh_error_zh(raw), raw


def test_specific_semantics_shadow_generic_codes() -> None:
    assert "上下文上限" in _oh_error_zh(
        "API error: Error code: 400 - maximum context length exceeded"
    )
    assert "未开通" in _oh_error_zh(
        "API error: Error code: 403 - AccessDenied.Unpurchased"
    )
    assert "403" in _oh_error_zh("API error: Error code: 403 - Forbidden")


# ── 状态码提取 ────────────────────────────────────────────────────

def test_extract_status_code_only_explicit_4xx_5xx() -> None:
    assert _extract_status_code("API error: Error code: 429 - ...") == 429
    assert _extract_status_code("status code=503 something") == 503
    assert _extract_status_code("status_code: 500") == 500
    assert _extract_status_code("Request timed out after 300 seconds") is None
    assert _extract_status_code("Error code: 200 OK") is None   # 不是错误码
    assert _extract_status_code("Error code: 1000 tokens") is None
    assert _extract_status_code("") is None
    assert _extract_status_code(None) is None


def test_generic_shell_is_not_registered_so_code_survives() -> None:
    """oh 外壳 "API error" 不入特征表 —— 否则它会抢在 HTTP 码兜底前命中、丢码号。"""
    text = _assert_chinese(_oh_error_zh("API error: Error code: 502 - bad gateway"))
    assert "HTTP 502" in text, text
    # 没码的壳仍然中文，落通用兜底
    text = _assert_chinese(_oh_error_zh("API error: Connection refused by proxy"))
    assert text == "模型响应异常，请稍后重试或切换其它模型"


# ── 跨方案约束：兜底句不得撞催答判据 ─────────────────────────────

def test_fallbacks_do_not_match_retriable_table() -> None:
    """用户可见的中文错误文案一律不得被当成可催答错料。

    催答判据已窄化为「oh catch-all 错误的完整中文句」，因此即使终态/兜底文案
    含「模型异常」四个连续字也不会进催答表（否则不可重试错误会白等预算）。
    """
    for raw in (
        "API error: Error code: 404 - {'error': {'type': 'weird_shape'}}",
        "Some brand new upstream failure wording",
        "Session is busy",
    ):
        zh = _oh_error_zh(raw)
        assert _retriable_model_error_kind(raw) is None, raw
        assert _retriable_model_error_kind(zh) is None, f"{raw!r} → {zh!r} 被误判可催答"
    # 平台自己产生的中文文案（终态计数句 / 通用异常兜底）同样不能算判据
    assert _retriable_model_error_kind(_retry_exhausted_hint(2)) is None
    assert _retriable_model_error_kind("模型异常，请稍后重试或切换其它模型") is None
    # 真正有意可催答的两类仍然命中
    assert _retriable_model_error_kind(_OH_UNEXPECTED_BACKEND_ERROR_ZH) == "model_error"
    assert _retriable_model_error_kind(EMPTY_REPLY_LABEL) == "empty_reply"


def test_dead_exact_match_dict_removed() -> None:
    """原 _OH_ERROR_ZH 精确匹配字典（"API error" → 中文）永不命中，已删除。"""
    import app.session.turn as turn_module

    assert not hasattr(turn_module, "_OH_ERROR_ZH")


# ── 权限说明中文化 ────────────────────────────────────────────────

def test_permission_reason_mapping() -> None:
    cases = {
        "Access denied: /root/.ssh/id_rsa is a sensitive credential path "
        "(matched built-in pattern '.ssh/')": "敏感凭据",
        "bash is explicitly denied": "已被禁用",
        "Path /etc/hosts matches deny rule: /etc/**": "禁止规则",
        "Command matches deny pattern: rm -rf": "禁止规则",
        "Plan mode blocks mutating tools until the user exits plan mode": "规划模式",
        "Mutating tools require user confirmation in default mode. "
        "Approve the prompt when asked": "交互审批",
    }
    for raw, fragment in cases.items():
        zh, matched = _oh_permission_reason_zh(raw)
        assert matched is True, raw
        assert fragment in _assert_chinese(zh), f"{raw!r} → {zh!r}"


def test_permission_reason_fallback_and_empty() -> None:
    zh, matched = _oh_permission_reason_zh("Some future oh rule says no")
    assert matched is False
    assert _assert_chinese(zh) == "该操作需要你确认后才会执行"
    # 原文为空/缺失：不编造文案，交回原值由卡片按无说明处理
    assert _oh_permission_reason_zh("") == ("", False)
    assert _oh_permission_reason_zh(None) == (None, False)


def test_map_event_rewrites_permission_reason_without_mutating_event() -> None:
    """审批帧里 permission 的 reason 换成中文；且不改写 BackendEvent 本身。"""
    raw = "Mutating tools require user confirmation in default mode."
    live = _live()
    event = BackendEvent(
        type="modal_request",
        modal={"kind": "permission", "request_id": "r-1", "tool_name": "write",
               "reason": raw},
    )
    frame = TurnHandler._map_event(None, live, event, 3)
    assert frame is not None
    assert frame["type"] == "approval_request"
    assert "交互审批" in frame["modal"]["reason"]
    # 拷贝式改写：事件对象仍持原文，避免后续日志/消费方拿到被污染的内容
    assert event.modal["reason"] == raw


def test_map_event_leaves_question_and_edit_diff_untouched() -> None:
    live = _live()
    question = BackendEvent(
        type="modal_request",
        modal={"kind": "question", "request_id": "r-2",
               "question": "Which layout do you prefer?"},
    )
    frame = TurnHandler._map_event(None, live, question, 0)
    assert frame is not None
    # 提问文案由模型自产，平台不翻译（也不该替模型改口）
    assert frame["modal"]["question"] == "Which layout do you prefer?"

    edit_diff = BackendEvent(
        type="modal_request",
        modal={"kind": "edit_diff", "request_id": "r-3", "path": "a.html",
               "diff": "+<h1>x</h1>"},
    )
    frame = TurnHandler._map_event(None, live, edit_diff, 0)
    assert frame is not None and frame["modal"]["diff"] == "+<h1>x</h1>"
