"""FastAPI 依赖注入与异常。

用户身份（参考 ppt_agent）：
- 中间件提取 X-User-Login-Name / X-User-Name 头，存入 ``request.state``，
  通过 ``get_guip_user_info()`` 暴露。
- login_name 统一由前端获取并注入（GUIP SDK / URL ?User=xxx / 降级默认值），
  后端不做任何 body 兜底；身份缺失（空 login_name）直接拒绝（401）。
- WebSocket 握手无法携带自定义头部，因此 user_login 走
  query param（前端 protocol.ts buildWsUrl 负责拼接）。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal


@dataclass(slots=True)
class GuipUserInfo:
    """用户身份（GUIP 平台 / URL ?User=xxx 传递）。"""
    login_name: str   # 登录名（唯一标识）——依赖保证非空
    user_name: str    # 中文姓名


async def get_guip_user_info(request: Request) -> GuipUserInfo:
    """从 HTTP 请求头提取用户身份。

    参考 ppt_agent：login_name 由前端统一获取后经头传递，后端信任该值并
    按此维度隔离数据。空值直接拒绝（401）——前端 initGuipUser 保证
    GUIP / URL / localStorage / 'local-dev' 四级降级后必有非空值。

    头缺失时回退 ``?user_login=`` query param：产物 URL 由 <iframe>/
    <video>/<a download> 等浏览器导航加载，无法携带自定义头（与 WS
    握手同一约束，见模块注释）；归属校验（_load_owned）不受影响。
    """
    login_name = getattr(request.state, "user_login_name", "").strip()
    if not login_name:
        login_name = request.query_params.get("user_login", "").strip()
    if not login_name:
        raise HTTPException(
            status_code=401,
            detail="身份缺失：请通过 X-User-Login-Name 头传递登录名",
        )
    return GuipUserInfo(
        login_name=login_name,
        user_name=getattr(request.state, "user_name", ""),
    )


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI 依赖注入：提供数据库会话，请求结束后自动关闭。"""
    async with SessionLocal() as session:
        yield session
