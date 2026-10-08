"""池容器「选 A 实际跑 B」缺陷的回归测试（同网关多模型场景）。

背景：池容器把 settings.json 当网关唯一事实源，而 oh 取当前模型的优先级是
「profile.last_model → profile.default_model」（顶层 flat ``model`` /
``last_model`` 都不参与这一层决策，后者甚至不是 Settings 字段）。旧实现只写了
``default_model`` 与顶层 ``last_model``，于是容器复用时上一会话 ``/model`` 落盘的
脏 last_model 静默压过本轮目标模型：界面显示默认模型，请求实际打到同网关的另一个
模型（URL/凭据相同，不报错，只能从计费与回答风格发现）。

覆盖点：
- ``_write_oh_settings``：目标模型同时写进 profile 的 default_model 与 last_model，
  并覆盖残留脏 last_model；
- 用容器内真实 openharness 解析（``load_settings``）确认「平台写入的目标模型 ==
  oh 生效模型」，并保留一条记录旧行为为何出错的对照用例；
- ``_clear_oh_last_model``：停用清脏值，且不动 default_model / allowed_models；
- ``_env_number``：openharness 调优 env 留空（compose 的 ``${X:-}``）/ 非法时回退
  默认，不把“写 settings.json”抛死；
- ``TurnHandler._warn_model_mismatch``：只在注册表生效且不一致时告警（写会话日志），
  一致 / 无注册表 / 无 state 时静默。

必须在项目 docker 环境内运行（conftest 的 session 级 autouse fixture 需要
PostgreSQL 可达）；用例本身不触库，也不得写容器的 /root/.openharness
（配置路径由参数注入 tmp_path，凭据写入被 monkeypatch 拦截）。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.config import ModelEntry, Settings
from app.pool import agent as pool_agent
from app.session import turn as turn_module

_PROFILE = "openai-compatible"

# 同一网关（同 base_url / 同 api_key）下的两个模型 —— 缺陷的触发前提
SAME_GATEWAY = [
    {"name": "m-first", "base_url": "https://gw.example/v1", "api_key": "sk-1", "api_format": "openai"},
    {"name": "m-second", "base_url": "https://gw.example/v1", "api_key": "sk-1", "api_format": "openai"},
]


def _stale_settings(last_model: str | None) -> dict:
    """构造「上一会话把 profile.last_model 写成 last_model」后留在容器里的配置。"""
    prof = {
        "label": "OpenAI-Compatible API",
        "provider": "openai",
        "api_format": "openai",
        "auth_source": "openai_api_key",
        "default_model": "m-first",
        "allowed_models": ["m-first", "m-second"],
        "base_url": "https://gw.example/v1",
    }
    if last_model is not None:
        prof["last_model"] = last_model
    return {"active_profile": _PROFILE, "profiles": {_PROFILE: prof}}


@pytest.fixture
def cfg_path(monkeypatch, tmp_path):
    """下发同网关注册表，并把配置读写与凭据写入都关在 tmp_path 里。"""
    monkeypatch.setenv("MODEL_GATEWAYS", json.dumps(SAME_GATEWAY))
    # oh 的 _apply_env_overrides 无条件吃这些 env，会盖掉文件里的解析结果；
    # openharness 调优类 env 在 compose 里以 ``${X:-}`` 透传（backend 容器内即空串），
    # 用例不依赖宿主机 .env 取值，一律清空走内置默认。
    for var in (
        "OPENHARNESS_MODEL",
        "OPENHARNESS_BASE_URL",
        "OPENHARNESS_API_FORMAT",
        "OPENAI_API_KEY",
        "MODEL_OPTIONS",
        "OPENHARNESS_TIMEOUT",
        "OPENHARNESS_CONTEXT_WINDOW_TOKENS",
        "OPENHARNESS_AUTO_COMPACT_THRESHOLD_TOKENS",
    ):
        monkeypatch.delenv(var, raising=False)
    # 凭据路径硬编码在 /root/.openharness：测试绝不碰容器的真实凭据
    monkeypatch.setattr(pool_agent, "_write_credentials", lambda api_key: None)
    path = tmp_path / "openharness" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def test_env_number_tolerates_empty_and_invalid(monkeypatch):
    """调优 env 留空/非法都回退默认，不把写配置流程抛死。"""
    monkeypatch.setenv("OPENHARNESS_TIMEOUT", "")
    assert pool_agent._env_number("OPENHARNESS_TIMEOUT", 600.0) == 600.0

    monkeypatch.setenv("OPENHARNESS_TIMEOUT", "  ")
    assert pool_agent._env_number("OPENHARNESS_TIMEOUT", 600.0) == 600.0

    monkeypatch.setenv("OPENHARNESS_TIMEOUT", "abc")
    assert pool_agent._env_number("OPENHARNESS_TIMEOUT", 600.0) == 600.0

    monkeypatch.setenv("OPENHARNESS_TIMEOUT", "90")
    assert pool_agent._env_number("OPENHARNESS_TIMEOUT", 600.0) == 90.0


def test_write_settings_survives_empty_tuning_env(cfg_path, monkeypatch):
    """回归：backend 容器内 OPENHARNESS_TIMEOUT=（空串）时写配置不得报错。"""
    monkeypatch.setenv("OPENHARNESS_TIMEOUT", "")
    monkeypatch.setenv("OPENHARNESS_CONTEXT_WINDOW_TOKENS", "")
    monkeypatch.setenv("OPENHARNESS_AUTO_COMPACT_THRESHOLD_TOKENS", "")

    pool_agent._write_oh_settings("m-first", cfg_path=cfg_path)

    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert raw["timeout"] == 600.0
    assert raw["profiles"][_PROFILE]["last_model"] == "m-first"


# ── _write_oh_settings：last_model 必须与 default_model 同步 ──────────────


def test_write_settings_pins_profile_last_model(cfg_path):
    """目标模型同时落进 profile 的 default_model 与 last_model。"""
    cfg_path.write_text(json.dumps(_stale_settings("m-second")), encoding="utf-8")

    pool_agent._write_oh_settings("m-first", cfg_path=cfg_path)

    prof = json.loads(cfg_path.read_text(encoding="utf-8"))["profiles"][_PROFILE]
    assert prof["default_model"] == "m-first"
    assert prof["last_model"] == "m-first"


def test_write_settings_without_stale_state_still_pins_last_model(cfg_path):
    """干净容器（无残留）同样写 last_model，避免依赖「文件里恰好没有脏值」。"""
    cfg_path.write_text(json.dumps(_stale_settings(None)), encoding="utf-8")

    pool_agent._write_oh_settings("m-second", cfg_path=cfg_path)

    prof = json.loads(cfg_path.read_text(encoding="utf-8"))["profiles"][_PROFILE]
    assert prof["default_model"] == "m-second"
    assert prof["last_model"] == "m-second"


def test_oh_resolves_model_written_by_platform(cfg_path):
    """容器内真实 oh 解析：平台写入的目标模型就是 oh 生效模型（缺陷的正向断言）。"""
    settings_mod = pytest.importorskip("openharness.config.settings")
    cfg_path.write_text(json.dumps(_stale_settings("m-second")), encoding="utf-8")

    pool_agent._write_oh_settings("m-first", cfg_path=cfg_path)

    assert settings_mod.load_settings(cfg_path).model == "m-first"


def test_oh_prefers_stale_last_model_over_default_only_written(cfg_path):
    """对照记录缺陷成因：只写 default_model（旧实现）时 oh 仍用脏 last_model。

    直接用文件改写模拟旧实现的输出（顶层 last_model 不是 oh 的字段），断言
    「目标模型没进 profile.last_model」必然导致用错模型 —— 一旦 oh 的优先级
    变了，本用例即告失败，提醒重新评估 _write_oh_settings 的写入面。
    """
    settings_mod = pytest.importorskip("openharness.config.settings")
    cfg_path.write_text(json.dumps(_stale_settings("m-second")), encoding="utf-8")

    legacy = json.loads(cfg_path.read_text(encoding="utf-8"))
    legacy["profiles"][_PROFILE]["default_model"] = "m-first"
    legacy["model"] = "m-first"
    legacy["last_model"] = "m-first"  # 旧实现写在顶层：oh 不认
    cfg_path.write_text(json.dumps(legacy), encoding="utf-8")

    assert settings_mod.load_settings(cfg_path).model == "m-second"


# ── 停用清脏值 ──────────────────────────────────────────────────────────


def test_clear_last_model_removes_dirty_value_only(cfg_path):
    """清 last_model，保留 default_model / allowed_models（下一会话仍知全集）。"""
    cfg_path.write_text(json.dumps(_stale_settings("m-second")), encoding="utf-8")

    assert pool_agent._clear_oh_last_model(cfg_path=cfg_path) is True

    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    prof = raw["profiles"][_PROFILE]
    assert "last_model" not in prof
    assert prof["default_model"] == "m-first"
    assert prof["allowed_models"] == ["m-first", "m-second"]


def test_clear_last_model_idempotent_and_tolerates_missing_file(cfg_path):
    """无脏值 / 文件不存在都不报错，返回 False（不触发多余写盘）。"""
    cfg_path.write_text(json.dumps(_stale_settings(None)), encoding="utf-8")
    assert pool_agent._clear_oh_last_model(cfg_path=cfg_path) is False

    missing = cfg_path.parent / "nope.json"
    assert pool_agent._clear_oh_last_model(cfg_path=missing) is False


# ── 实际模型与请求模型不一致的告警 ──────────────────────────────────────


def _entries() -> list[ModelEntry]:
    return [ModelEntry(**item) for item in SAME_GATEWAY]


@pytest.fixture
def captured_events(monkeypatch):
    """收集写入会话日志的告警行（不触碰 data/logs 真实文件）。"""
    calls: list[tuple[str, str, str]] = []

    async def fake_log_event(session_id: str, level: str, message: str) -> None:
        calls.append((session_id, level, message))

    monkeypatch.setattr(turn_module.log_stream, "log_event", fake_log_event)
    monkeypatch.setattr(Settings, "effective_models", property(lambda self: _entries()))
    return calls


async def test_warn_model_mismatch_logs_when_oh_reports_other_model(captured_events):
    handler = turn_module.TurnHandler()
    live = SimpleNamespace(sid="sid-1", extra_args=["--model", "m-first"])

    await handler._warn_model_mismatch(live, {"model": "m-second"})

    assert captured_events
    sid, level, message = captured_events[0]
    assert (sid, level) == ("sid-1", "warn")
    assert "m-first" in message and "m-second" in message


async def test_warn_model_mismatch_silent_on_match(captured_events):
    handler = turn_module.TurnHandler()
    live = SimpleNamespace(sid="sid-1", extra_args=["--model", "m-first"])

    await handler._warn_model_mismatch(live, {"model": "M-First"})
    await handler._warn_model_mismatch(live, None)
    await handler._warn_model_mismatch(
        SimpleNamespace(sid="sid-1", extra_args=[]), {"model": "m-second"}
    )

    assert captured_events == []


async def test_warn_model_mismatch_skipped_without_registry(monkeypatch, captured_events):
    """未配 MODELS 的降级部署：--model 可能是 alias，比对无意义。"""
    monkeypatch.setattr(Settings, "effective_models", property(lambda self: []))
    handler = turn_module.TurnHandler()
    live = SimpleNamespace(sid="sid-1", extra_args=["--model", "sonnet"])

    await handler._warn_model_mismatch(live, {"model": "claude-sonnet-4-6"})

    assert captured_events == []
