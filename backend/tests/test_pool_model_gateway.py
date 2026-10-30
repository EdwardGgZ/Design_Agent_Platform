"""池容器模型网关解析的回归测试。

覆盖点：
- ``_pick_gateway_entry``：未指定模型取首个条目；显式指定但未命中返回 None，
  不再静默回退 entries[0]（否则会把 last_model 写成 Glm5.1，界面却显示
  用户选的 Ds v4 flash）；
- ``_write_oh_settings``：显式未知模型抛 ValueError（/activate 失败快速化），
  显式命中模型写入后 last_model/default_model 与目标一致；未指定模型时用
  首个条目作为容器启动默认。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import app.pool.agent as agent


_GATEWAYS = [
    {
        "name": "glm-5.1",
        "base_url": "https://gateway.example/v1",
        "api_key": "sk-glm",
        "api_format": "openai",
    },
    {
        "name": "ds-v4-flash",
        "base_url": "https://gateway.example/v1",
        "api_key": "sk-ds",
        "api_format": "openai",
    },
]


@pytest.fixture(autouse=True)
def _gateways(monkeypatch):
    monkeypatch.setenv("MODEL_GATEWAYS", json.dumps(_GATEWAYS))
    monkeypatch.setattr(agent, "_write_credentials", lambda _key: None)
    yield


def test_pick_gateway_entry_defaults_to_first_without_model() -> None:
    entry = agent._pick_gateway_entry(None)
    assert entry is not None
    assert entry["name"] == "glm-5.1"


def test_pick_gateway_entry_matches_explicit_model() -> None:
    entry = agent._pick_gateway_entry("ds-v4-flash")
    assert entry is not None
    assert entry["name"] == "ds-v4-flash"


def test_pick_gateway_entry_rejects_explicit_unknown() -> None:
    assert agent._pick_gateway_entry("Ds v4 flash") is None


def test_write_settings_rejects_explicit_unknown_without_overwriting(
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "settings.json"
    cfg_path.write_text(
        json.dumps(
            {
                "profiles": {
                    "openai-compatible": {"last_model": "glm-5.1"},
                }
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError):
        agent._write_oh_settings("Ds v4 flash", cfg_path=cfg_path)

    written = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert written["profiles"]["openai-compatible"]["last_model"] == "glm-5.1"


def test_write_settings_writes_explicit_model_and_reads_back(tmp_path: Path) -> None:
    cfg_path = tmp_path / "settings.json"
    agent._write_oh_settings("ds-v4-flash", cfg_path=cfg_path)

    written = json.loads(cfg_path.read_text(encoding="utf-8"))
    profile = written["profiles"]["openai-compatible"]
    assert profile["last_model"] == "ds-v4-flash"
    assert profile["default_model"] == "ds-v4-flash"
    assert "ds-v4-flash" in profile["allowed_models"]
    assert written["model"] == "ds-v4-flash"


def test_write_settings_without_model_uses_first_entry(tmp_path: Path) -> None:
    cfg_path = tmp_path / "settings.json"
    agent._write_oh_settings(None, cfg_path=cfg_path)

    written = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert written["profiles"]["openai-compatible"]["last_model"] == "glm-5.1"
