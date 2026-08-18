"""视频生成插件路由 —— 宣传视频 API 端点。"""

from fastapi import APIRouter

from app.plugins.hyperframes.schemas import VideoCreateRequest, VideoSessionResponse

router = APIRouter(prefix="/video", tags=["视频生成"])


@router.post("/create", response_model=VideoSessionResponse)
async def create_video_session(req: VideoCreateRequest):
    """创建视频生成会话。"""
    # TODO: 对接 sessions router 的 create_session 逻辑
    return VideoSessionResponse(
        session_id="placeholder-video",
        status="created",
    )


@router.get("/templates")
async def list_templates():
    """列出可用的视频模板。"""
    return {"templates": []}
