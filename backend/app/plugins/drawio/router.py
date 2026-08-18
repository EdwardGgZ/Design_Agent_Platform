"""DrawIO 插件路由 —— 架构图 / 流程图设计 API 端点（Demo 骨架）。"""

from fastapi import APIRouter

from app.plugins.drawio.schemas import DrawioCreateRequest, DrawioSessionResponse

router = APIRouter(prefix="/drawio", tags=["DrawIO 设计"])


@router.post("/create", response_model=DrawioSessionResponse)
async def create_drawio_session(req: DrawioCreateRequest):
    """创建 DrawIO 设计会话。"""
    # TODO: 对接 sessions router 的 create_session 逻辑
    return DrawioSessionResponse(
        session_id="placeholder-drawio",
        status="created",
    )


@router.get("/templates")
async def list_templates():
    """列出可用的图表模板。"""
    return {"templates": []}
