"""前端设计插件 Schema —— UI 原型设计专属数据模型。"""

from pydantic import BaseModel


class FrontendCreateRequest(BaseModel):
    """前端页面生成请求。"""

    prompt: str
    framework: str = "html"  # html / react / vue
    style: str = "tailwind"  # tailwind / material / shadcn


class FrontendSessionResponse(BaseModel):
    """前端设计会话创建响应。"""

    session_id: str
    session_type: str = "design-taste-frontend"
    status: str = "created"
