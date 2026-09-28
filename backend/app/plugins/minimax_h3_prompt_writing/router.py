"""MiniMax H3 提示词改写插件路由 —— H3 提示词 API 端点（Demo 骨架）。"""

from fastapi import APIRouter

from app.plugins.minimax_h3_prompt_writing.schemas import (
    H3PromptCreateRequest,
    H3PromptSessionResponse,
)

router = APIRouter(prefix="/h3-prompt", tags=["H3 提示词"])


@router.post("/create", response_model=H3PromptSessionResponse)
async def create_h3_prompt_session(req: H3PromptCreateRequest):
    """创建 H3 提示词改写会话。"""
    # TODO: 对接 sessions router 的 create_session 逻辑
    return H3PromptSessionResponse(
        session_id="placeholder-h3-prompt",
        status="created",
    )


@router.get("/modes")
async def list_input_modes():
    """列出支持的输入模式。"""
    return {"modes": ["T2VA", "I2VA", "FL2VA", "L2VA", "Ref2VA"]}
