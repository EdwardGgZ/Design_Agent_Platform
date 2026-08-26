"""会话层异常类。

集中定义，避免 supervisor 与各 mixin 模块互相 import 形成循环依赖。
"""


class SessionNotFound(KeyError):
    """会话不存在（注册表中查不到 sid）。"""


class SessionBusy(Exception):
    """已有对话轮次在进行中（单写者约束）。"""


class TurnCapExceeded(Exception):
    """轮次并发上限被突破。"""


class BackendCrashed(Exception):
    """表示子进程在轮次中途退出（与错误分开处理）。"""
