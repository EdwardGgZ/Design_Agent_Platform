"""服务端安全校验模块。

仅保留 extra_args 白名单与取值校验——已移除 API Key / resolve_tenant 相关逻辑。
用户身份现由前端 GUIP SDK 或 URL ?User=xxx 参数传递（X-User-Login-Name 头），
后端不做独立鉴权。
"""

from __future__ import annotations


class InvalidArgError(ValueError):
    """extra_args 校验失败。"""
    pass


# ── extra_args 白名单 ──
# 仅允许这些 CLI 参数通过 extra_args 传入（--permission-mode / --cwd /
# --api-key / --resume / --backend-only 始终由服务端注入，客户端不可覆盖）。
_ALLOWED_ARGS: frozenset[str] = frozenset(
    {
        "--model",
        "--base-url",
        "--api-url",
        "--api-format",
        "--api-key",
        "--max-turns",
        "--provider",
        "--verbose",
        "--debug",
        "--log-level",
        "--system-prompt",
        "--append-system-prompt",
    }
)


def vet_extra_args(args: list[str]) -> list[str]:
    """校验 extra_args 白名单和取值约束。

    规则：
    1. 参数名必须在白名单内
    2. 不包含空格（防止参数注入）
    3. 参数值不可为空（单独标志无效）
    """
    for i, arg in enumerate(args):
        if i % 2 == 1:
            # 参数值：不能为空、不能以 - 开头
            if not arg or arg.startswith("-"):
                raise InvalidArgError(
                    f"extra_args[{i}] 无效取值: {arg!r}"
                )
            if " " in arg:
                raise InvalidArgError(
                    f"extra_args[{i}] 取值包含空白: {arg!r}"
                )
        else:
            # 参数名：必须在白名单内
            if arg not in _ALLOWED_ARGS:
                raise InvalidArgError(
                    f"extra_args[{i}] 不允许: {arg!r} "
                    f"(白名单: {', '.join(sorted(_ALLOWED_ARGS))})"
                )
    return args
