"""视频生成插件 Schema —— 宣传视频专属数据模型。"""

from pydantic import BaseModel


class VideoCreateRequest(BaseModel):
    """视频生成请求。"""

    prompt: str
    aspect_ratio: str = "16:9"  # 16:9 / 9:16 / 1:1
    duration_hint: str = "30s"  # 建议时长


class VideoSessionResponse(BaseModel):
    """视频生成会话创建响应。"""

    session_id: str
    session_type: str = "hyperframes"
    status: str = "created"
