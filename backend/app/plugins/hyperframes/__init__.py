"""视频生成插件 —— 宣传视频 / 多媒体内容（GA 完整）。"""

from app.plugins.hyperframes.archiver import HyperframesArchiver

__all__ = ["HyperframesArchiver"]


def register(_register_plugin) -> None:
    """插件自注册 —— 用于自动发现。目前由 registry._register_builtins() 处理。"""
    pass
