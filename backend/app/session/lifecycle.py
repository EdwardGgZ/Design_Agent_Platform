"""会话状态机 —— 所有允许的转换都在一个地方定义。

会话从 ``COLD`` → ``WARM`` → ``HOT`` → ``HOT_STREAMING`` → ``WARM`` 的生命周期流转。
外部入口点必须通过 ``transition()`` 才能修改状态，以保证并发安全。

实现变更 2：支持恢复补丁。
"""

from __future__ import annotations

import enum
import logging
from typing import Optional

log = logging.getLogger(__name__)


class SessionState(str, enum.Enum):
    """会话的持久化状态。

    含义：
      RESERVED       - 请求已受理但尚未有资源
      COLD           - 已持久化 / 无活跃运行时
      WARM           - 运行时存在，但无活跃的 oh 对话轮次
      HOT            - oh 子进程正在运行，等待用户输入
      HOT_STREAMING  - oh 正在流式输出响应
      DRAINING       - 等待优雅关闭（WS 桥）

    状态图（除 UNKNOWN 外的所有状态均可重启留存）：
      RESERVED → COLD → WARM ↔ HOT ↔ HOT_STREAMING
                        ↑↓                 ↑↓
                        ├──────────────────┘
                        DRAINING → COLD
    """

    UNKNOWN = "unknown"
    RESERVED = "reserved"
    CREATING = "creating"  # 后端进程正在启动中
    COLD = "cold"
    WARM = "warm"
    HOT = "hot"
    HOT_STREAMING = "hot_streaming"
    DRAINING = "draining"
    FAILED = "failed"  # 会话创建/恢复失败


# 恢复阶段锁定：恢复进行中被锁定在 RECOVERING 状态。
# 在重启存活场景下，节点死亡后锁自动失效（Redis 锁 TTL）。
RECOVERY_LOCK_STATE = "recovering"


# ── 判定函数 ─────────────────────────────────────────────────────────


def is_live_process(state: SessionState) -> bool:
    """底层子进程是否处于"存活"状态。"""
    return state in (SessionState.WARM, SessionState.HOT, SessionState.HOT_STREAMING)


# ── 允许的转换表 ──────────────────────────────────────────────────────

# 原文 "alphabetically sorted" — 完全重构后不再适用，保留此注释仅作说明。
_ALLOWED: dict[SessionState, set[SessionState]] = {
    SessionState.UNKNOWN: {SessionState.COLD},
    SessionState.RESERVED: {SessionState.CREATING, SessionState.COLD, SessionState.WARM},
    SessionState.CREATING: {SessionState.COLD, SessionState.WARM},
    SessionState.COLD: {SessionState.CREATING, SessionState.WARM},
    SessionState.WARM: {SessionState.HOT, SessionState.COLD, SessionState.DRAINING},
    SessionState.HOT: {SessionState.HOT_STREAMING, SessionState.WARM, SessionState.COLD, SessionState.FAILED},
    SessionState.HOT_STREAMING: {SessionState.HOT, SessionState.WARM, SessionState.COLD, SessionState.FAILED},
    SessionState.DRAINING: {SessionState.COLD},
    SessionState.FAILED: {SessionState.COLD},
}


def _str_keys(d: dict[SessionState, set[SessionState]]) -> dict[str, set[str]]:
    # 必须用 .value（"creating"）而非 str(k)（py3.11 下为
    # "SessionState.CREATING"），否则查表永远落空。
    return {k.value: {v.value for v in vs} for k, vs in d.items()}


_ALLOWED_STR_KEYS: dict[str, set[str]] = _str_keys(_ALLOWED)


class IllegalTransition(ValueError):
    """跨无效的会话状态边界转换。"""


def transition(
    current: Optional[str],
    target: SessionState,
    *,
    session_id: str = "",
) -> SessionState:
    """原子状态转换，若不在允许的转换表中则报错。

    作为特殊例外：允许从 None 转换到 COLD（初始化创建路径）。
    ``current`` 兼容枚举成员与字符串值（调用方两处风格混用）。
    """
    cur: str = "None" if current is None else (
        current.value if isinstance(current, SessionState) else current
    )
    allowed = _ALLOWED_STR_KEYS.get(cur)
    target_str = str(target.value)

    if current is None and target == SessionState.COLD:
        return target

    if allowed is None:
        msg = f"未知状态 {cur}"
        raise IllegalTransition(msg)

    if target_str not in allowed:
        msg = f"{session_id}: 不允许的状态转换 {cur} → {target_str}"
        raise IllegalTransition(msg)

    return target
