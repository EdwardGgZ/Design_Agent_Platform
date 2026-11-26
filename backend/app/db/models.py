"""会话服务的 SQLAlchemy ORM 模型。

四张表 —— ``conversations``、``conversation_turns``、``module_access_daily``、
``module_access_user_mark`` —— 部署于共享 Postgres 实例。轮次的产物与收藏
状态（``artifacts`` / ``saved_at`` 列）内嵌于轮次行，不再设独立表。

模型统一收敛于数据库层包 ``app/db/``（原 ``app/models.py``，见包文档）。

会话没有 ``lease_token`` —— 那是 ``service/`` 特有的无状态回放机制；
有状态会话不可重放。
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    JSON,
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

    注意：本枚举映射为 PostgreSQL 原生枚举类型 ``sessiontype``（非字符串列），
    新增成员必须同步走 ``app/db/init.py`` 的 ``ALTER TYPE ... ADD VALUE IF NOT
    EXISTS`` 幂等迁移，否则存量库插入新值会报 invalid input value。
    """
    DESIGN_TASTE_FRONTEND = "design-taste-frontend"
    # 存量页面编辑：与生成共用同一套技能目录 / 工作区模块，仅提示词与上传语义不同。
    # 独立的 session_type 让两个专区的会话列表天然隔离（列表接口按类型过滤）。
    DESIGN_TASTE_FRONTEND_EDIT = "design-taste-frontend-edit"
    DRAWIO_SKILL = "drawio-skill"
    HYPERFRAMES = "hyperframes"
    MINIMAX_H3_PROMPT_WRITING = "minimax-h3-prompt-writing"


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
    generation_mode: Mapped[str] = mapped_column(
        String(24), nullable=False, default="default", server_default="default"
    )
    extra_args: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 列表
    # 用户自定义会话标题（PATCH /v1/sessions/{sid} 重命名）。NULL = 未重命名，
    # 列表 / 详情展示回退首轮 prompt 截断值（派生逻辑见 routers/sessions.py）；
    # 上限 100 字符与前端输入框 maxLength 对齐。
    title: Mapped[str | None] = mapped_column(String(100), nullable=True)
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
    linked_org_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="",
        comment="GUIP 所属机构",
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
    # 本轮产物元数据（JSON 对象，一轮恰好一个产物——locate_output_file 单文件
    # 定位）。结构与原 turn_artifacts 行一致：
    #   {storage_kind, storage_key, filename, file_size_bytes,
    #    duration_seconds, resolution, fps}
    # 裁剪（retain_artifact_turns）= 删存储对象 + **storage_key 置 None**
    # （其余元数据保留，供成果数统计与审计——"该轮曾生成产物"可考），
    # 软删除 / 会话终结则整体清空本列。两个状态按 storage_key 区分：
    #   - storage_key 有值  → 现役产物（可预览 / 下载 / 收藏）
    #   - storage_key 为 None → 已裁剪（不可预览，但 artifacts 非空 → 计入成果数）
    # 注意 JSON 列默认 none_as_null=False：Python None 落库为 JSON "null"
    # （非 SQL NULL），判"artifacts 是否有值"用 json_typeof。
    artifacts: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 收藏标记（个人空间）：null=未收藏；非 null=收藏时刻。收藏产物文件
    # 深拷贝到**收藏专用桶**（storage_for_saved：不设 ILM，长期保存，独立于
    # 会话桶的一月一清），预览/下载走收藏桶路径 —— 会话删除、产物裁剪、
    # MinIO 存档过期均不影响已收藏作品。收藏者恒为会话所有者（按
    # login_name 隔离）。统计「收藏数」= saved_at 非空行数；每用户有
    # 收藏数量上限（settings.saved_artifacts_limit，默认 50）。
    saved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 收藏产物在收藏桶内的对象键（saved_at 非空时必有值）。
    saved_storage_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # 工具调用过程明细（JSON 数组，元素结构见 recovery_context.append_turn_event）。
    # 轮次终态时一次性写入 —— 一行即一轮的完整记录：
    #   prompt（用户诉求）+ tool_events（执行过程）+ assistant_text（最终回复）。
    # 供历史回显（前端）与中断恢复上下文（LLM）两处消费。内容**已裁剪**：
    # Write 类入参含完整文件内容，不裁剪时单轮可达数十 KB（口径见
    # recovery_context._TOOL_INPUT_CHARS 等）；单轮累计有 64 KiB 硬上界，
    # 超限降级为 omitted 占位事件。无需行级明细表 —— 事件只按轮次整体
    # 消费（回显按轮拉全、恢复只取最近一轮），从不按事件粒度查询/分页。
    tool_events: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON
    # 【deprecated】旧版中断轮次保存点（已由 tool_events + prompt +
    # assistant_text 实时生成恢复叙述取代）。仅保留列以读取存量数据 ——
    # 旧轮次无 tool_events 时回退本字段拼上下文；新代码不再写入。
    recovered_context: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


def artifact_kind_from_session_type(session_type: "SessionType | str") -> str:
    """将会话技能类型映射到作品大类（用于个人空间分类与统计）。

    入参可能是 ``SessionType`` 枚举（SQLAlchemy Enum 列回读）或字符串，
    **MUST 先取 ``.value``**：本类是 ``str`` 混入枚举而非 ``StrEnum``，
    ``str(成员)`` 得到 ``"SessionType.DESIGN_TASTE_FRONTEND"`` 而不是值，
    直接当 key 会全部落到 ``"other"`` —— 表现为个人空间收藏卡片封面
    回退成默认图标（kind 不再等于 html/video），角标恒为 FILE。
    """
    value = session_type.value if isinstance(session_type, SessionType) else str(session_type)
    mapping = {
        SessionType.DESIGN_TASTE_FRONTEND.value: "html",
        # 存量页面编辑的产物是页面源码，归 html 大类：个人空间沿用网页缩略图
        # 与「UI · 智能设计」标签，不需要为它新增一种封面形态。
        SessionType.DESIGN_TASTE_FRONTEND_EDIT.value: "html",
        SessionType.HYPERFRAMES.value: "video",
        SessionType.DRAWIO_SKILL.value: "drawio",
        # H3 提示词为纯文本产物，落 other（当前该类型无 TurnArtifact，仅占位显式声明）
        SessionType.MINIMAX_H3_PROMPT_WRITING.value: "other",
    }
    return mapping.get(value, "other")


class ModuleAccessDaily(Base):
    """模块访问的按日聚合（``access_count`` / ``active_user_count`` 的数据源）。

    一行 = (Asia/Shanghai 某日 × 某模块) 的进入次数，写入时原子累加。
    行数只随天数增长（一天最多 3 行，约 1.1k 行/年）—— 只存聚合计数，
    不落每次点击的原始明细。

    ``day`` 由 Python 侧按 Asia/Shanghai 归日（口径见 ``app/stats/aggregator``
    的时区约定），不使用数据库日期函数 —— 生产与单测均为 PostgreSQL，
    时区语义一致。``session_type`` 取值由 ``routers/stats.py`` 的 Pydantic
    白名单校验保证合法。

    建表由 ``app/db/init.py`` 的 ``init_db()`` 启动时以 ``create_all`` 幂等
    完成 —— 本表与全部模型同注册于 ``Base.metadata``，无独立手工建表 DDL
    （项目无 Alembic，见设计决策）。
    """

    __tablename__ = "module_access_daily"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    session_type: Mapped[str] = mapped_column(
        String(32),
        primary_key=True,
        comment="SessionType 枚举值（design-taste-frontend / drawio-skill / hyperframes）",
    )
    access_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, comment="当日进入次数（累计器）"
    )
    active_user_count: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=0,
        comment="当日进入模块的去重用户数（活跃量，每天每人只 +1）",
    )


class ModuleAccessUserMark(Base):
    """模块访问的用户去重标记（累计活跃量 ``active_user_count`` 的数据源）。

    一行 = 某用户曾进入过某模块，``last_counted_day`` 记录其**最近一次**被
    计入的日期。行数上界 = 用户数 × 模块数（内网规模数百行），**恒定不增长**。

    用途是「当天是否已计入」的判定：只有上次计入日期早于今天时才 +1，
    从而实现**每天每人只去重一次**——不需要保存历史每一天的活跃明细。

    行永不删除，因此本表同时就是"所有曾访问过该模块的用户全集"，累计
    ``active_user_count`` 直接来自本表（点击侧）；实际使用量
    ``actual_user_count`` 另由会话侧（``conversations``）统计，二者
    各有单一数据源、互不求并集。

    空 ``login_name`` 不写入本表 —— 沿用"空名计入事件计数、不计入用户数"口径。
    """

    __tablename__ = "module_access_user_mark"

    session_type: Mapped[str] = mapped_column(String(32), primary_key=True)
    login_name: Mapped[str] = mapped_column(
        String(128), primary_key=True, comment="GUIP 登录名"
    )
    last_counted_day: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        comment="最近一次计入 active_user_count（活跃量）的 Asia/Shanghai 日期",
    )
