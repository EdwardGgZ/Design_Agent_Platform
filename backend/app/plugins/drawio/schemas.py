"""DrawIO 插件 Schema —— 流程图设计专属数据模型。"""

from pydantic import BaseModel


class DrawioCreateRequest(BaseModel):
    """DrawIO 图表生成请求。"""

    prompt: str
    diagram_type: str = "flowchart"  # flowchart / architecture / uml / mindmap


class DrawioSessionResponse(BaseModel):
    """DrawIO 会话创建响应。"""

    session_id: str
    session_type: str = "drawio-skill"
    status: str = "created"
