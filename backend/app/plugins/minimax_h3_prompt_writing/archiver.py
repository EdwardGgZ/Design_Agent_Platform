"""minimax-h3-prompt-writing 技能归档器 —— 全工作目录 tar.gz。

改写产物为纯文本提示词，无构建产物；与视频插件同样按整工作空间快照
存档 / 恢复，直接复用 HyperframesArchiver 的打包与安全解压实现。
"""

from __future__ import annotations

from app.plugins.hyperframes.archiver import HyperframesArchiver


class H3PromptWritingArchiver(HyperframesArchiver):
    """MiniMax H3 提示词改写技能的存档/恢复策略。

    存档: 整个工作空间打包为 project.tar.gz，排除 node_modules 等忽略项。
    恢复: 解压 project.tar.gz 到工作空间根目录。
    """
