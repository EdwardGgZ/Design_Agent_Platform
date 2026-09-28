"""MiniMax H3 提示词改写插件 —— 多模态请求改写为 MiniMax H3 视频生成提示词。"""

from app.plugins.minimax_h3_prompt_writing.archiver import H3PromptWritingArchiver

__all__ = ["H3PromptWritingArchiver"]


def register(_register_plugin) -> None:
    """插件自注册 —— 用于自动发现。目前由 registry._register_builtins() 处理。"""
    pass
