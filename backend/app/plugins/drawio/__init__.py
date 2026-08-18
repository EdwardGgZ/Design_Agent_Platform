"""DrawIO 插件 —— 架构图 / 流程图设计（Demo 骨架）。"""

from app.plugins.drawio.archiver import DrawioArchiver

__all__ = ["DrawioArchiver"]


def register(_register_plugin) -> None:
    """插件自注册 —— 用于自动发现。目前由 registry._register_builtins() 处理。"""
    pass
