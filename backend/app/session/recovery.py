"""有状态服务重启时的会话恢复决策。

核心决策入口：``resolve_for_conversation`` —— 判断某个 conversation 对应
的会话是否有存活实例，决定 RESUME（恢复上下文）还是 NO_RESUME。

注意：LiveSession 无 ``conversation_id`` 字段，但 ``live.sid`` 与
Conversation.id 同源（create 时即用 conv.id 注册），因此按 sid 匹配。
"""

from __future__ import annotations

import enum
import logging

from app.session.lifecycle import SessionState

log = logging.getLogger(__name__)


class ResumeDecision(enum.Enum):
    """控制连接恢复时是否自动重连到现有会话。"""

    RESUME = "resume"  # 恢复现有会话
    NO_RESUME = "no_resume"  # 不恢复，回退到 COLD


class RecoveryFailedError(Exception):
    """所有可配置的重试次数均已耗尽后恢复失败。"""


# 变更 2：每个暴露的错误码作为原因属性挂载，其余部分按模型输出。
RECOVERY_FAILED_CODE = "RECOVERY_FAILED"


async def resolve_for_conversation(
    session_type: str,
    *,
    conversation_id: str | None = None,
) -> ResumeDecision:
    """判断是否应恢复某个 conversation 对应的会话。

    检查指定 session_type + conversation_id 是否有存活的会话：
    - 如果有且在运行中 → 返回 RESUME
    - 否则 → 返回 NO_RESUME（重新创建或回落到 COLD）
    """
    if not conversation_id:
        return ResumeDecision.NO_RESUME

    try:
        from app.session.supervisor import get_supervisor

        sv = get_supervisor()
        if not sv:
            return ResumeDecision.NO_RESUME

        # 遍历当前存活会话，检查是否有匹配的 conversation。
        # 注意：LiveSession 没有 conversation_id 字段，但 ``live.sid`` 与
        # Conversation.id 同源（supervisor 注册时即用 conv.id），
        # 因此直接用 sid 匹配（此前 getattr 永远 None → 永远 NO_RESUME）。
        for sid, live in sv.list_live().items():
            if (
                live.session_type == session_type
                and str(live.sid) == conversation_id
                and live.state not in (SessionState.FAILED, SessionState.DRAINING)
            ):
                log.info(
                    "找到可恢复会话 %s (conv=%s, type=%s)",
                    sid,
                    conversation_id,
                    session_type,
                )
                return ResumeDecision.RESUME
    except Exception:
        log.exception("resolve_for_conversation 查询失败")

    return ResumeDecision.NO_RESUME
