"""会话 API 的 Pydantic 请求 / 响应 Schema。"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.db.models import SessionStatus, SessionType, TurnStatus
from app.security import vet_extra_args, InvalidArgError


# ── 请求模型 ───────────────────────────────────────────────────────

# 对话轮次提交文本的最大长度唯一来源。同时被 REST schema（下方）和
# WS submit 分支引用，确保跨协议传输的长度上限保持一致。
# 与前端 MAX_INPUT_LENGTH 对齐。
MAX_TURN_TEXT_LEN = 32000

GenerationMode = Literal["default", "pc", "mobile"]


class SessionCreateRequest(BaseModel):
    session_type: SessionType = Field(..., description="会话对应的设计技能类型")
    generation_mode: GenerationMode = Field(
        default="default", description="原型生成模式：默认 / 行内 PC 端 / 行内移动端"
    )

    @field_validator("session_type")
    @classmethod
    def _reject_deprecated_session_type(cls, v: SessionType) -> SessionType:
        # minimax-h3-prompt-writing：能力已剥离至 VideoClaw（内嵌 OpenHarness 自建），
        # 枚举成员仅为可读存量会话保留；创建会话在此显式拒绝（422），
        # 避免落到 registry 缺项处变成 500。
        if v is SessionType.MINIMAX_H3_PROMPT_WRITING:
            raise ValueError(
                "session_type 'minimax-h3-prompt-writing' 已废弃："
                "该能力已剥离，请调用方自建 OpenHarness 服务"
            )
        return v

    # 前端 ExecutionPolicy 的两个值：full_auto（无值守）/ default（审批需客户端回复）。
    permission_policy: str = Field(default="full_auto", pattern="^(full_auto|default)$")
    extra_args: list[str] = Field(default_factory=list, max_length=50)
    # 前端（OpenHarness 主 agent 模型切换通道①）实际发出的字段名：
    # 建会话时把 --model <name> 注入此列表。后端需接收并与 extra_args 合并。
    extra_oh_args: list[str] = Field(default_factory=list, max_length=50)
    # 登录名仍只认请求头 X-User-Login-Name（身份唯一标识，ASCII，全端点都要，
    # GET/DELETE 无 body 可带）；中文姓名 / 机构名不能放在头里（Headers 值
    # 仅允许 ISO-8859-1，中文会被浏览器直接拒绝），改随本 body 传递。
    user_name: str = Field(default="", max_length=128)
    linked_org_name: str = Field(default="", max_length=128)

    @field_validator("extra_args", "extra_oh_args")
    @classmethod
    def _vet_extra_args(cls, v: list[str]) -> list[str]:
        try:
            return vet_extra_args(v)
        except InvalidArgError as exc:
            raise ValueError(str(exc)) from exc

    @model_validator(mode="after")
    def _validate_generation_mode(self) -> "SessionCreateRequest":
        if (
            self.generation_mode != "default"
            and self.session_type is not SessionType.DESIGN_TASTE_FRONTEND
        ):
            raise ValueError("仅 UI 原型会话支持 PC 端或移动端生成规范")
        return self


class SessionRenameRequest(BaseModel):
    """重命名会话（PATCH /v1/sessions/{sid}）。

    标题为用户可见的展示名，仅本人可改（按 login_name 校验归属）。
    - 前后空白自动去除；去除后为空串 → 视为「清除自定义标题」，
      列表回退展示首轮 prompt（等价于恢复默认）；
    - 上限 100 字符，与前端输入框 maxLength 对齐。
    """

    title: str = Field(max_length=100, description="新的会话标题（空白=恢复默认）")

    @field_validator("title")
    @classmethod
    def _strip_title(cls, v: str) -> str:
        return v.strip()


class ModelTypeInfo(BaseModel):
    """模型下拉项（GET /v1/sessions/model-types）。

    value 即传给 oh 的 --model 名称（网关按此路由到具体模型）。
    base_url 为该模型对应的网关地址（多网关模式下一模型一 URL，
    同 URL 模型共用同一网关，不同 URL 各自独立）；不返回密钥。
    """
    value: str
    label: str
    description: str = ""
    base_url: str | None = None
    # 是否多模态（MODELS 的 multimodal 标记）：前端据此标「(多模态)」
    multimodal: bool = False
    # 允许使用该模型的 session_type 列表；空列表表示所有界面通用
    session_types: list[str] = Field(default_factory=list)


class TurnSubmitRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TURN_TEXT_LEN)
    # 静默切换执行策略：随轮次提交携带，与本会话当前策略不同时后端
    # 内部下发 /permissions set（不回显前端）。
    permission_mode: str | None = Field(default=None, pattern="^(full_auto|default)$")
    # 上传的需求说明文档文件名列表（按 basename 匹配工作区之外的
    # requirement-docs/{sid}/ 目录）。提交时平台会把解析出的 markdown 内容
    #（或解析提示）注入到 text 之前作为「需求说明文档」。
    files: list[str] | None = Field(default=None, max_length=20)


class UploadDocResponse(BaseModel):
    """需求文档 / 待改源文件上传结果。"""

    filename: str
    # requirement-docs/ 目录下的展示路径（该目录位于会话工作区之外，
    # module 级 requirement-docs/{sid}/），如「requirement-docs/需求说明.pdf」
    path: str
    size: int
    # Agent 解析产物的预期路径（与源文件同目录、同名 .md），
    # 如「requirement-docs/需求说明.md」；role=source 时为空串 ——
    # 源文件不做文本解析，没有对应的 .md 产物。
    markdown_path: str
    # 上传角色：requirement（需求文档，默认）/ source（待编辑页面本身）
    role: str = "requirement"
    message: str = ""
    # 本次上传（含淘汰）后，会话内当前留存的源文件总数；供前端展示
    # 「会话内共 N 个文件」，让跨轮累计计数有意义。
    total: int = 0
    # 本次上传触发自动淘汰的源文件名（超出会话上限的最旧文件），前端据此
    # 移除对应附件卡并提示用户；空列表表示未发生淘汰。
    evicted: list[str] = []
    # 是否已镜像到会话容器：False 表示只落在 backend，容器仍是旧快照
    # （槽位未激活 / 网络失败等），下一轮对话提交前会重试。
    synced: bool = True


class ApprovalRequest(BaseModel):
    request_id: str
    allowed: bool = True
    # 枚举约束（SS-15）：未验证的 reply 会直接传入子进程协议；
    # 不符合枚举值的输入在 Pydantic 校验阶段即被拒绝（422）。
    reply: str | None = Field(default=None, pattern="^(once|always|reject)$")
    answer: str | None = None  # 用于提问模态框


# ── 响应模型 ───────────────────────────────────────────────────────

class SessionResponse(BaseModel):
    id: uuid.UUID
    status: SessionStatus
    session_type: SessionType
    generation_mode: GenerationMode = "default"
    permission_policy: str
    # 用户自定义会话标题（PATCH 重命名写入）；None=未重命名，前端回退展示
    # 首轮 prompt 或「新会话」占位。列表接口 SessionSummary.title 同源。
    title: str | None = None
    # 会话当前使用的模型（``extra_args`` 中的 ``--model`` 取值；None=后端默认）。
    # 运行时 ``/model`` 切换后该值随之变化 —— 前端据此在「切换会话」时回显
    # 该会话实际在用的模型，而不是沿用平台级默认偏好（避免显示态漂移）。
    model: str | None = None
    turn_count: int
    session_id: str | None = None
    created_at: datetime
    last_active_at: datetime
    ws_url: str | None = None
    # 是否有轮次正在生成（同 SessionSummary.busy）。
    busy: bool = False
    # 对终结态（CLOSED）或已软删除（deleted）的会话为 True——仅可查看历史，
    # 不可继续交互。由生命周期阶段 + deleted 标记派生。
    read_only: bool = False
    # GUIP 用户身份
    login_name: str = ""
    user_name: str = ""
    linked_org_name: str = ""

    model_config = {"from_attributes": True}


class ToolEventResponse(BaseModel):
    """单条工具过程事件（对应 ``turn_events`` 行），供历史回显。

    ``payload`` 结构与事件类型绑定：
    - ``kind="call"``   → ``{"input": <入参对象>}``
    - ``kind="result"`` → ``{"output": <结果文本>}``

    两者均为**已裁剪**内容（口径见 ``recovery_context`` 的
    ``_TOOL_INPUT_CHARS`` / ``_TOOL_OUTPUT_CHARS``）；超单轮上界时
    ``payload=None`` 且 ``truncated=True``，前端据此显示「内容已省略」。
    """

    seq: int
    kind: str
    tool_name: str
    is_error: bool = False
    payload: dict[str, Any] | None = None
    truncated: bool = False


class TurnResponse(BaseModel):
    turn_id: uuid.UUID
    turn_index: int
    status: TurnStatus
    prompt: str
    assistant_text: str | None = None
    error_message: str | None = None
    # 镜像 WS turn_complete 帧的产物标记，使 REST 回退路径的
    # 产物预览 / 下载行为与 WS 路径保持一致。
    has_artifact: bool = False
    # 产物真实文件名（artifacts["filename"]，如 index.html）——仅前端展示用
    # （预览标题 / 卡片名）。产物定位仍 MUST 走 (会话, 轮次)：同名文件在
    # 多轮、跨会话普遍存在（原型页每轮都可能叫 index.html），文件名不唯一。
    filename: str | None = None
    # 收藏标记（个人空间）：null=未收藏；非 null=收藏时刻。收藏后重开会话，
    # 前端据此点亮收藏按钮（数据源为轮次行 saved_at，随历史轮次一次性返回）。
    saved_at: datetime | None = None
    # 工具调用过程明细（按 seq 升序）。此前过程只经 WS 推送给当次连接，
    # 刷新即丢失；落库后由本字段回显。旧轮次无事件时为空列表。
    tool_events: list[ToolEventResponse] = Field(default_factory=list)
    started_at: datetime
    finished_at: datetime | None = None

    model_config = {"from_attributes": True}


class SessionSummary(BaseModel):
    """``GET /v1/sessions`` 的列表元素（session-history-switch D7/D9）。

    ``resumable`` / ``read_only`` 是前端唯一的决策输入——
    客户端永远不应自行解析内部 ``status`` 枚举值。
    """

    session_id: uuid.UUID
    status: SessionStatus
    session_type: SessionType
    generation_mode: GenerationMode = "default"
    # 展示标题：优先用户自定义标题（PATCH 重命名），否则回退首轮对话的
    # prompt 截断至 80 字符；两者皆无（0-turn 且未重命名）时为 None。
    title: str | None = None
    turn_count: int
    # 会话当前使用的模型（同 SessionResponse.model）：列表页直接携带，
    # 使「切换会话」时无需等详情接口即可回显该会话的真实模型。
    model: str | None = None
    resumable: bool
    read_only: bool
    # 是否有轮次正在生成（LiveSession.busy 的映射，跨标签页/连接的全局判据）。
    # 前端据此在「切走/新建让位」时跳过他页正在生成的会话，不 force 强杀。
    busy: bool = False
    created_at: datetime
    last_active_at: datetime
    # GUIP 用户身份
    login_name: str = ""
    user_name: str = ""

    model_config = {"from_attributes": True}


class SessionListResponse(BaseModel):
    items: list[SessionSummary]
    total: int
    limit: int
    offset: int


class TurnListResponse(BaseModel):
    """``GET /v1/sessions/{sid}/turns`` 的历史对话轮次（游标分页）。"""

    items: list[TurnResponse]
    total: int


class ArtifactResponse(BaseModel):
    artifact_id: uuid.UUID
    turn_index: int
    storage_kind: str
    filename: str | None = None
    file_size_bytes: int | None = None
    duration_seconds: float | None = None
    resolution: str | None = None
    fps: int | None = None

    model_config = {"from_attributes": True}


class DeleteResponse(BaseModel):
    session_id: uuid.UUID
    status: SessionStatus
    # 删除的权威信号：软删除仅置位该标记，status 保持原生命周期值不变。
    deleted: bool = True
    message: str


class SkillTypeInfo(BaseModel):
    """前端技能选择列表的条目（GET /v1/sessions/skill-types）。"""
    type: str
    display_name: str
    description: str
    default_permission_policy: str


class HealthResponse(BaseModel):
    status: str
    db: str
    # P1-3 可观测字段：服务版本（pyproject source of truth）——实况验收/
    # 排障时可直接从 healthz 读取。
    version: str


class ReadyResponse(BaseModel):
    status: str
    db: str
    live_sessions: int
    capacity: int


# ── 个人空间：作品收藏与任务统计 ────────────────────────────────────


class SavedArtifactResponse(BaseModel):
    """收藏条目 —— 数据源为已收藏的轮次行（收藏并入轮次，无独立收藏表）。"""

    conversation_id: uuid.UUID
    turn_index: int
    skill: str
    kind: str  # html | video | drawio | other
    title: str | None
    filename: str | None
    file_size_bytes: int | None
    saved_at: datetime
    # 产物完成时间（轮次 finished_at，用于卡片展示作品日期；空回退 saved_at）。
    finished_at: datetime | None = None


class SavedArtifactListResponse(BaseModel):
    items: list[SavedArtifactResponse]
    total: int
    limit: int
    offset: int


class UserStatsResponse(BaseModel):
    # 完成数 = 用户所有未软删会话里 artifacts 非空的轮次数。
    completed_count: int
    # 收藏数 = saved_at 非空的轮次数。
    saved_count: int


class ArtifactCountsResponse(BaseModel):
    """个人空间 tab 徽章计数（GET /v1/users/me/artifact-counts）。

    ``artifact_counts``：session_type → 该能力域产物数（未软删会话里
    ``artifacts`` 非空的轮次数），口径与前端 ``ArtifactProvider.aggregate``
    的 ``refs.length`` 一致，但一次请求即出全部能力域 —— 后者是 1+N 次请求
    （会话列表 + 每会话一轮 turns），无法用于**未点开** tab 的徽章预取。
    无产物的能力域缺省不在字典里，前端按 0 处理。
    ``saved_count``：收藏数（``saved_at`` 非空轮次数，**不过滤**会话软删 ——
    收藏文件已深拷贝独立存活，与 ``/users/me/saved-artifacts`` 口径一致）。
    """

    artifact_counts: dict[str, int] = {}
    saved_count: int = 0


class UserStatsItem(BaseModel):
    """单用户（按 login_name 聚合）的作品 / 收藏明细。"""

    login_name: str
    user_name: str | None = None
    completed_count: int
    saved_count: int


class SkillStatsItem(BaseModel):
    """按技能类型聚合的作品 / 收藏明细。"""

    skill: str
    kind: str | None = None
    completed_count: int
    saved_count: int


class SiteStatsResponse(BaseModel):
    """全站聚合：所有用户总作品数 / 总收藏数，以及按用户、按技能的下钻。

    不引入任务表：完成数直接来自 ``turn_artifacts``（JOIN 未软删会话），
    收藏数来自 ``saved_artifacts``。
    """

    total_completed_count: int
    total_saved_count: int
    user_count: int
    # 按用户分组明细（仅统计有作品或收藏的用户）。
    by_user: list[UserStatsItem]
    # 按技能分组明细。
    by_skill: list[SkillStatsItem]


# ── 分模块使用统计（module-usage-stats）────────────────────────────────

class ModuleAccessRequest(BaseModel):
    """模块访问埋点请求体：仅接受统计白名单内的 session_type。

    白名单来自 ``STATS_MODULES`` 配置（``settings.stats_module_types``，
    默认为 UI 生成 / UI 编辑 / 画图 / 视频四个模块）——未列入白名单的模块
    （如 minimax-h3-prompt-writing）埋点返回 422，保证"配置排除即完全不统计"。
    """

    session_type: SessionType = Field(..., description="模块对应的设计技能类型")

    @field_validator("session_type")
    @classmethod
    def _vet_session_type(cls, v: SessionType) -> SessionType:
        from app.stats.aggregator import module_session_types

        if v.value not in module_session_types():
            raise ValueError(f"不支持的模块: {v.value}")
        return v


class ModuleStatsItem(BaseModel):
    """单个模块的统计（key 为展示短名，session_type 为后端枚举值）。

    用户维度拆成**两个互不包含**的口径，避免"点击用户"与"会话用户"求并集
    （前者只有计数、没有身份，无法并集；且当天建会话的人几乎必然先进过
    模块页，两者高度重叠，直接相加会把活跃人数近乎翻倍）：

    - ``active_user_count``（活跃量）：进入过模块的去重用户，点击侧。
      最小粒度（日 × 模块）内按人去重，**向上聚合可加**（跨模块、跨天求和
      得到"人次/人天"）。
    - ``actual_user_count``（实际量）：真正产生会话或轮次的去重用户，会话侧。
      身份信息本来就有，故跨模块与跨天**均可去重，不可加**。
    """

    key: str
    session_type: str
    access_count: int
    session_count: int
    turn_count: int
    # 成果数：artifacts 有值的轮次行数（一轮一个产物；产物裁剪只清
    # storage_key、保留元数据，故三模块均按每轮计数）。
    artifact_count: int
    active_user_count: int
    actual_user_count: int


class ModuleStatsOverviewItem(ModuleStatsItem):
    """累计口径专用的模块统计：在通用指标上补充「多轮深度」。

    ``round2_user_count`` / ``round3_user_count``：曾在该模块做到第 2 轮 /
    第 3 轮的去重用户数（``turn_index >= 1`` / ``>= 2``，序号从 0 开始）。
    同一用户多个会话只算一人。

    只用于 ``/v1/stats/overview``（累计）。按日口径不提供这两项 ——
    「曾做到第 2 轮的用户」是累计概念，按日切分会让同一用户在多天重复
    出现，读起来像"人数翻倍"，容易误判。
    """

    round2_user_count: int
    round3_user_count: int


class ModuleStatsOverview(BaseModel):
    """分模块使用统计：三模块明细 + 合计。

    累计口径下两个用户指标均为跨模块整体去重值，MUST NOT 由三模块求和得到。
    """

    modules: list[ModuleStatsOverviewItem]
    totals: dict[str, int]


# ── 按日分模块使用统计（module-usage-daily-stats）────────────────────

class StatsRange(BaseModel):
    """查询窗口：[start_date, end_date] 共 days 天（按 Asia/Shanghai 归日）。"""

    days: int
    start_date: date
    end_date: date


class StatsTotals(BaseModel):
    """计数汇总（不含明细）：按日条目用它，明细另有同级 ``by_module``。"""

    access_count: int
    session_count: int
    turn_count: int
    # 成果数：artifacts 有值的轮次行数（口径见 ModuleStatsItem.artifact_count）。
    artifact_count: int
    # 活跃量：区间为逐日之和（人天口径，可加）。
    active_user_count: int
    # 实际量：区间整体跨天去重，非每日值求和（不可加）。
    actual_user_count: int


class StatsWindowTotals(StatsTotals):
    """区间总数：计数汇总 + 三模块明细（仅区间用，逐日明细见 ``daily[].by_module``）。"""

    by_module: list[ModuleStatsItem]


class UserModuleStatsItem(BaseModel):
    """单用户当日在某模块的会话侧明细（无访问/活跃：点击侧不可归人）。

    只含会话 / 轮次 / 成果三项 —— ``access_count`` / ``active_user_count``
    是 (日 × 模块) 聚合值、无 ``login_name``，无法下钻到用户（口径见
    ``app/stats/aggregator.aggregate_window``）。
    """

    key: str
    session_type: str
    session_count: int
    turn_count: int
    artifact_count: int


class UserDailyStatsItem(BaseModel):
    """单用户当日明细：跨模块汇总 + 分模块（均为会话侧计数）。

    ``login_name`` 为 GUIP 登录名（唯一标识），``user_name`` 为中文姓名
    （会话未带姓名时为 None）。三项总量为该用户当日跨模块之和。
    """

    login_name: str
    user_name: str | None = None
    session_count: int
    turn_count: int
    artifact_count: int
    by_module: list[UserModuleStatsItem]


class DailyStatsItem(BaseModel):
    """单日统计：日期 + 当天汇总（计数）+ 三模块明细 + 逐用户下钻明细。"""

    date: date
    totals: StatsTotals
    by_module: list[ModuleStatsItem]
    # 当天按用户下钻（仅会话侧：会话/轮次/成果），按活动量倒序。
    by_user: list[UserDailyStatsItem]


class StatsDailyResponse(BaseModel):
    """按日统计响应：**先区间总数，后逐日详情**（daily 按日期降序）。"""

    range: StatsRange
    totals: StatsWindowTotals
    daily: list[DailyStatsItem]
