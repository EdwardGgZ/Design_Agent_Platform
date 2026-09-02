"""会话服务（spec D5）的 SQLAlchemy ORM 模型。

三张表 —— ``conversations``、``conversation_turns``、``turn_artifacts`` ——
部署于共享 Postgres 实例。

会话没有 ``lease_token`` —— 那是 ``service/`` 特有的无状态回放机制；
有状态会话不可重放（spec 非目标）。
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)

sa_false = false
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class SessionStatus(str, enum.Enum):
    """会话生命周期枚举（与 internal-status-conventions.md 对齐）。

    仅保留四个有真实写入路径的生命周期态：
    - CREATING：创建中（默认初始态）
    - LIVE：主 agent 进程已启动并可交互
    - COLD：无活跃容器（含启动/恢复失败后的可重试态）
    - CLOSED：显式关闭 / 已终结

    删除由独立的 ``Conversation.deleted`` 布尔标记承载，不污染 ``status``。
    """

    CREATING = "creating"
    LIVE = "live"
    COLD = "cold"
    CLOSED = "closed"


class SessionStatusReason:
    """``Conversation.status_reason``（String(64)）的受控词汇表。

    新增原因必须在此处作为常量添加——禁止在调用处直接使用裸字符串——
    以保证词汇表可审查并避免失控扩散。该列故意设计为自由格式
    （非 Postgres 枚举），以便后续原因（如 ``idle_eviction``、``manual_close``）
    无需迁移即可添加。
    """
    GATEWAY_RESTART = "gateway_restart"


# ── 会话设计技能类型（单会话单技能，创建后不可变更）───────────────────


class SessionType(str, enum.Enum):
    """会话加载的设计技能类型。

    一个会话只能使用一种设计技能；创建时选定，存储后不可切换。
    """
    DESIGN_TASTE_FRONTEND = "design-taste-frontend"
    DRAWIO_SKILL = "drawio-skill"
    HYPERFRAMES = "hyperframes"


class TurnStatus(str, enum.Enum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    TIMED_OUT = "timed_out"


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        Index("ix_conversations_login_created", "login_name", "created_at"),
        # 按日统计（GET /v1/stats/daily）按时间窗口扫描本表且不带 login_name
        # 前缀，复合索引用不上，需要 created_at 单列索引。
        Index("ix_conversations_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    session_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    workspace_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[SessionStatus] = mapped_column(
        # values_callable: 存储小写值 ("creating"...) ——
        # 与 pg 枚举定义一致（枚举名默认大写）。
        Enum(SessionStatus, values_callable=lambda e: [m.value for m in e]),
        nullable=False,
        default=SessionStatus.CREATING,
        index=True,
    )
    permission_policy: Mapped[str] = mapped_column(
        String(32), nullable=False, default="full_auto"
    )
    extra_args: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 列表
    # 会话所属设计技能类型（单会话单技能，创建后不可变更）
    session_type: Mapped[SessionType] = mapped_column(
        Enum(SessionType, values_callable=lambda e: [m.value for m in e]),
        nullable=False,
        index=True,
    )
    # GUIP 用户身份（内网环境由前端注入真实值，dev 时为降级默认值）。
    # 仅用于会话归属与审计，不做独立鉴权。
    login_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="",
        comment="GUIP 登录名（唯一标识）",
    )
    user_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="",
        comment="GUIP 中文姓名",
    )
    turn_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_active_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # session-lifecycle-convergence (A)：网关将会话降级为非活跃状态的原因
    # （如 "gateway_restart"）。正常活跃/终结态转换时为 NULL。
    status_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 软删除标记：DELETE 接口仅置位，不物理删除记录（历史消息/文件元数据保留，
    # 仅从默认列表隐藏；实际产物文件从 MinIO 清理）。删除的权威信号，
    # 与 status 解耦——删除后 status 保持原值不变。
    deleted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_false(), default=False, index=True
    )


class ConversationTurn(Base):
    __tablename__ = "conversation_turns"
    __table_args__ = (
        UniqueConstraint("conversation_id", "turn_index", name="uq_turns_conv_idx"),
        # 按日 turn_count 按 started_at 归日（本表无 created_at），需该列索引。
        Index("ix_conversation_turns_started_at", "started_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    turn_index: Mapped[int] = mapped_column(Integer, nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    assistant_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[TurnStatus] = mapped_column(
        # 与 Conversation.status 相同的 values_callable 原理（pg 枚举匹配）。
        Enum(TurnStatus, values_callable=lambda e: [m.value for m in e]),
        nullable=False,
        default=TurnStatus.RUNNING,
    )
    usage: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON
    # 中断轮次保存点：平台侧对"被中断那一轮"的独立快照，用于恢复时把上下文
    # 接回去。与 oh 的 --resume 消息快照解耦——oh 中断轮次不落盘（避免把
    # 未闭合的 tool_calls 写入而触发下一轮 LLM API 400），因此平台单独把
    # 本轮已观察到的语义正确事件（prompt / assistant 文本 / 工具调用与结果）
    # 持久化于此，恢复时拼成一段上下文叙述注入新会话（不依赖 oh 内存消息）。
    recovered_context: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TurnArtifact(Base):
    __tablename__ = "turn_artifacts"
    __table_args__ = (
        Index("ix_turn_artifacts_turn", "conversation_id", "turn_index"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    turn_index: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="local")
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    filename: Mapped[str | None] = mapped_column(String(256), nullable=True)
    file_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(nullable=True)
    resolution: Mapped[str | None] = mapped_column(String(32), nullable=True)
    fps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


def artifact_kind_from_session_type(session_type: "SessionType | str") -> str:
    """将会话技能类型映射到作品大类（用于个人空间分类与统计）。"""
    mapping = {
        SessionType.DESIGN_TASTE_FRONTEND.value: "html",
        SessionType.HYPERFRAMES.value: "video",
        SessionType.DRAWIO_SKILL.value: "drawio",
    }
    return mapping.get(str(session_type), "other")


class SavedArtifact(Base):
    """个人空间收藏（收藏制）。

    - ``artifact_id`` 引用原 ``turn_artifacts`` 行的元数据（不依赖原会话是否存活）。
    - 收藏时物理文件已从原 ``storage_key`` 深拷贝到独立的
      ``artifact/{artifact_id}/...`` 路径（见 routers/saved_artifacts.py），
      因此原会话被软删除、MinIO 会话目录被清空时，已收藏作品不受影响。
    - 完成数（作品数）由 ``turn_artifacts`` 聚合统计，与收藏数（本表行数）分开。
    """

    __tablename__ = "saved_artifacts"
    __table_args__ = (
        UniqueConstraint(
            "user_login", "artifact_id", name="uq_saved_user_artifact"
        ),
        Index("ix_saved_artifacts_login_created", "user_login", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_login: Mapped[str] = mapped_column(
        String(128), nullable=False, default="",
        comment="收藏者 GUIP 登录名",
    )
    artifact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("turn_artifacts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    turn_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    skill: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="other")
    title: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # 深拷贝后的用户独立存储键：artifact/{artifact_id}/{filename}
    saved_storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    storage_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="local")
    filename: Mapped[str | None] = mapped_column(String(256), nullable=True)
    file_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ModuleAccessLog(Base):
    """模块访问埋点（分模块使用统计 access_count 的数据源）。

    每条记录代表一次"进入模块"（前端埋点上报，每次进入 +1，不做用户去重）。
    ``session_type`` 存储 ``SessionType`` 枚举的字符串值（与
    ``Conversation.session_type`` 对齐，如 ``design-taste-frontend``），
    插入值由 ``routers/stats.py`` 的 Pydantic 白名单校验保证合法。

    建表与索引不依赖 ``Base.metadata.create_all``：由 ``main.py`` 启动路径
    的显式幂等 DDL 迁移负责（项目无 Alembic，见设计决策）。
    """

    __tablename__ = "module_access_log"
    __table_args__ = (
        Index("ix_module_access_log_session_created", "session_type", "created_at"),
        # 按日统计按时间窗口全量扫描（不按 session_type 过滤），需 created_at 单列索引。
        Index("ix_module_access_log_created_at", "created_at"),
    )

    # SQLite（测试/内存库）不支持 BIGINT 自增主键，降级为 INTEGER 以保留
    # autoincrement 语义；PostgreSQL 上仍为 BIGSERIAL。
    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    session_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        comment="SessionType 枚举值（design-taste-frontend / drawio-skill / hyperframes）",
    )
    login_name: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="GUIP 登录名"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
