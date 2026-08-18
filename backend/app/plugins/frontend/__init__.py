"""前端设计插件 —— UI 原型设计（GA 完整）。"""

from app.plugins.frontend.archiver import FrontendArchiver

__all__ = ["FrontendArchiver"]


def register(_register_plugin) -> None:
    """插件自注册 —— 用于自动发现。目前由 registry._register_builtins() 处理。"""
    pass
