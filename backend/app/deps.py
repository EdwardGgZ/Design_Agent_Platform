"""FastAPI 依赖注入。

用户身份（参考 ppt_agent）：
- 中间件提取 X-User-Login-Name 头（登录名，ASCII，全端点鉴权 / 隔离用），
  存入 ``request.state``，通过 ``get_guip_user_info()`` 暴露。
  中文姓名 / 机构名不走头（Headers 值仅 ISO-8859-1），由创建会话的 body
  传入，头读取仅作旧客户端兜底。
- login_name 统一由前端获取并注入（GUIP SDK / URL ?User=xxx / 降级默认值），
  后端不做任何 body 兜底；身份缺失（空 login_name）直接拒绝（401）。
- WebSocket 握手无法携带自定义头部，因此 user_login 走
  query param（前端 protocol.ts buildWsUrl 负责拼接）。

数据库会话依赖 ``get_db`` 已随数据库层收敛到 ``app.db``（见 ``app/db/`` 包），
本文件仅保留身份相关依赖。
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException, Request


@dataclass(slots=True)
class GuipUserInfo:
    """用户身份（GUIP 平台 / URL ?User=xxx 传递）。"""
    login_name: str   # 登录名（唯一标识）——依赖保证非空
    user_name: str    # 中文姓名
    linked_org_name: str = ""  # 所属机构（GUIP 下发，可空）


async def get_guip_user_info(request: Request) -> GuipUserInfo:
    """从 HTTP 请求头提取用户身份。

    参考 ppt_agent：login_name 由前端统一获取后经头传递，后端信任该值并
    按此维度隔离数据。空值直接拒绝（401）——前端 initGuipUser 按
    URL ?User= > GUIP 实时 > localStorage 三级解析，都拿不到就是无身份
    （不再降级 'local-dev' 假身份），此时请求不带头、由本依赖 401 拒绝。

    其余 GUIP 用户参数（user_name / linked_org_name）由创建会话的 body
    传递；X-User-Name / X-Linked-Org-Name 头仅作旧客户端兜底。

    头缺失时回退 ``?user_login=`` query param：产物 URL 由 <iframe>/
    <video>/<a download> 等浏览器导航加载，无法携带自定义头（与 WS
    握手同一约束，见模块注释）；归属校验（_load_owned）不受影响。
    """
    login_name = getattr(request.state, "user_login_name", "").strip()
    if not login_name:
        # 回退仅限只读 GET：产物 URL 由 <iframe>/<video>/<a download> 等浏览器
        # 导航加载、无法携带自定义头，所以这类读取必须允许 query param。
        # 写接口（POST/DELETE：收藏、上传、统计）一律要求走头部 —— 否则
        # 任何人只要拼一个 ?user_login=他人登录名 就能冒名写入/越权读取，
        # 因为该值没有任何签名或校验。
        if request.method == "GET":
            login_name = request.query_params.get("user_login", "").strip()
    if not login_name:
        raise HTTPException(
            status_code=401,
            detail="身份缺失：请通过 X-User-Login-Name 头传递登录名",
        )
    return GuipUserInfo(
        login_name=login_name,
        user_name=getattr(request.state, "user_name", ""),
        linked_org_name=getattr(request.state, "linked_org_name", ""),
    )
