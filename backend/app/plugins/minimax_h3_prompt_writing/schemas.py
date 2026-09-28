"""MiniMax H3 提示词改写插件 Schema —— H3 提示词专属数据模型。"""

from pydantic import BaseModel


class H3PromptCreateRequest(BaseModel):
    """H3 提示词改写请求。"""

    prompt: str
    # 输入模式：T2VA / I2VA / FL2VA / L2VA / Ref2VA
    input_mode: str = "T2VA"
    # 目标视频时长（4~15 秒）
    duration_hint: str = "8s"


class H3PromptSessionResponse(BaseModel):
    """H3 提示词改写会话创建响应。"""

    session_id: str
    session_type: str = "minimax-h3-prompt-writing"
    status: str = "created"
