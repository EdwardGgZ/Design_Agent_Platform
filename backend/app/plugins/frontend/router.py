"""前端设计插件路由 —— UI 原型设计 API 端点。"""

from fastapi import APIRouter

from app.plugins.frontend.schemas import FrontendCreateRequest, FrontendSessionResponse

router = APIRouter(prefix="/ui", tags=["前端设计"])


@router.post("/create", response_model=FrontendSessionResponse)
async def create_frontend_session(req: FrontendCreateRequest):
    """创建前端设计会话（通过 sessions 通用接口创建）。"""
    # TODO: 对接 sessions router 的 create_session 逻辑
    return FrontendSessionResponse(
        session_id="placeholder-frontend",
        status="created",
    )


@router.get("/templates")
async def list_templates():
    """列出可用的前端设计模板。"""
    return {"templates": []}
