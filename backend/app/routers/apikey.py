"""API Key 热更新运维接口：查看状态、手动触发一次拉取与推送。

令牌规则与模型配置接口一致：未配置 API_KEY_ADMIN_TOKEN 时内网开放，
配置后必须在 X-Config-Token 头携带同一令牌。
"""

from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException

from app.config import settings
from app.services import apikey_updater

router = APIRouter(prefix="/v1/apikey", tags=["apikey"])


def _require_admin_token(x_config_token: str | None) -> None:
    expected = settings.apikey_admin_token.strip()
    if expected and (x_config_token or "") != expected:
        raise HTTPException(status_code=401, detail="API Key 配置令牌无效")


@router.get("/status")
async def apikey_status(x_config_token: str | None = Header(default=None)):
    """查看热更新状态（Key 只返回前缀，绝不回传明文）。"""
    _require_admin_token(x_config_token)
    return apikey_updater.get_status()


@router.post("/refresh")
async def apikey_refresh(x_config_token: str | None = Header(default=None)):
    """立即拉取一次 Key 并推送到所有池容器（不改变后台定时计划）。"""
    _require_admin_token(x_config_token)
    if not settings.apikey_hot_update_enabled:
        raise HTTPException(status_code=409, detail="API Key 热更新未启用")
    ok = await apikey_updater.update_apikey()
    return {"ok": ok, **apikey_updater.get_status()}
