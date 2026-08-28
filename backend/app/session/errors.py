"""会话层异常类。

集中定义，避免 supervisor 与各 mixin 模块互相 import 形成循环依赖。
"""


class SessionNotFound(KeyError):
    """会话不存在（注册表中查不到 sid）。"""

    def __str__(self) -> str:
        # KeyError 的默认 str 对参数调 repr：若参数是 UUID 对象会输出
        # "UUID('...')" 并被当作消息透传给前端。这里显式 str 化，
        # 保证对外文案为 "会话不存在: 2e5f..." 而非 Python repr。
        arg = self.args[0] if self.args else ""
        return f"会话不存在: {arg}"


class SessionBusy(Exception):
    """已有对话轮次在进行中（单写者约束）。"""


class TurnCapExceeded(Exception):
    """轮次并发上限被突破。"""


class BackendCrashed(Exception):
    """表示子进程在轮次中途退出（与错误分开处理）。"""
