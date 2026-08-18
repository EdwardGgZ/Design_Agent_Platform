"""节点级凭证网关 —— LLM 密钥解析（每次 spawn 即时读取，无缓存）。

凭证优先级链（固定顺序，session-credential-gateway spec）:

    PROVIDER_API_KEY                   ← 网关级显式覆盖
    > OPENAI_API_KEY / ANTHROPIC_API_KEY  ← 进程环境变量
    > global settings.json api_key        ← 节点全局配置
    > none                                ← 无注入 + 警告

env-var 名称映射: ``profiles[active_profile].auth_source`` →
(``openai_api_key`` → ``OPENAI_API_KEY``, ``anthropic_api_key`` → ``ANTHROPIC_API_KEY``)
回退到 ``api_format`` 推断。

读取策略
  - os.environ 和全局 settings.json 每次调用实时读取
  - 凭证轮换后下次 spawn 立即生效，无需重启服务
  - 文件不存在 / 损坏 → 该优先级层级缺席（降级，永不崩溃）
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import structlog

from app.config import settings

logger = structlog.get_logger(__name__)

# auth_source → oh 进程实际读取的环境变量名
_AUTH_SOURCE_ENV = {
    "openai_api_key": "OPENAI_API_KEY",
    "anthropic_api_key": "ANTHROPIC_API_KEY",
}
# api_format → 回退映射
_API_FORMAT_ENV = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}


def _load_global_settings() -> dict:
    """读取节点全局 settings.json；任何失败降级为空 dict。"""
    try:
        raw = json.loads(
            Path(settings.global_settings_path).read_text(encoding="utf-8"),
        )
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _target_env_var(cfg: dict) -> str | None:
    """推断后端的活跃 provider profile 将查找哪个环境变量。"""
    profiles = cfg.get("profiles")
    active = cfg.get("active_profile")
    if isinstance(profiles, dict) and isinstance(active, str):
        profile = profiles.get(active)
        if isinstance(profile, dict):
            env_var = _AUTH_SOURCE_ENV.get(str(profile.get("auth_source", "")).lower())
            if env_var:
                return env_var
    return _API_FORMAT_ENV.get(str(cfg.get("api_format", "")).lower())


def resolve_provider_credential() -> tuple[str, str] | None:
    """解析本次 spawn 需要注入的 ``(env_var, key)``。

    每次 spawn 调用一次 —— 刻意无缓存实现轮换无需重启。
    返回 None 时调用方不注入任何内容，后端回退到继承环境 / 自身配置。
    """
    cfg = _load_global_settings()
    env_var = _target_env_var(cfg)
    if env_var is None:
        logger.warning(
            "credential_env_var_undetermined",
            path=str(settings.global_settings_path),
        )
        return None
    file_key = cfg.get("api_key")
    key = (
        os.environ.get("PROVIDER_API_KEY")
        or os.environ.get(env_var)
        or (file_key if isinstance(file_key, str) and file_key else None)
    )
    if key:
        return (env_var, key)
    logger.warning("no_provider_credential_resolved", env_var=env_var)
    return None
