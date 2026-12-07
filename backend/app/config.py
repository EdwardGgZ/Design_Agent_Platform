"""应用配置 —— 基于 pydantic-settings。

遵循 service/app/config.py 约定（无前缀，环境变量名 = 字段名大写，
如 db_url → DB_URL；SecretStr agent_api_key），
并增加会话生命周期、预暖池、MinIO 存档等模块专属配置。
"""

from pathlib import Path
from typing import Any, Iterable

import logging

from pydantic import AliasChoices, BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)


class ModelEntry(BaseModel):
    """模型注册表条目（MODELS 多网关模式，可选）。

    name 即传给 oh 的 --model 取值，支持逗号分隔多个模型名（同一网关的
    多模型写在一个条目里，effective_models 自动展开为独立条目，展开结果
    直接进入 oh 的 allowed_models）。base_url / api_key / api_format 为该
    条目网关参数；base_url / api_key 可省略：默认继承"默认网关"（注册表
    中第一个带 base_url 的条目），同网关模型只需写 name，避免重复配置；
    不同提供商（不同 URL / 不同 Key）则各自写全即可独立路由。
    """

    name: str
    # 前端展示别名（可选）：留空时前端显示 name；配置后前端下拉与按钮
    # 显示 display_name，底层调网关 / --model / 热更新仍使用真实的 name。
    display_name: str = ""
    base_url: str = ""
    api_key: str = ""
    api_format: str = "openai"
    # 多模态标记：该模型可直接读图（作为主模型时由 oh 把图片以 ImageBlock
    # 直接送进对话）。图片解析用的 vision 模型是平台级旁路配置，见下方
    # vision_model —— 与 MODELS 注册表、前端模型下拉无关。
    multimodal: bool = False
    # 模型说明文案：前端下拉项 hover 提示直接取此值，随 MODELS 注册表
    # 经 /model-types 下发；测试/正式环境各自 .env 配置，前端无需改代码。
    description: str = ""
    # 允许使用该模型的 session_type 列表（如 ["design-taste-frontend"] 或
    # ["design-taste-frontend-edit"]）。留空表示所有界面通用。
    session_types: list[str] = Field(default_factory=list)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ── 数据库 ──
    db_url: str = "postgresql+asyncpg://localhost:5432/oh"

    # ── 存储 ──
    artifact_dir: Path = Path("/var/openharness/artifacts")
    workspace_root: Path = Path("/workspaces")
    # 工作区同步忽略模式（逗号分隔），注入预暖池容器作为 WORKSPACE_SYNC_IGNORE
    workspace_sync_ignore: str = "node_modules,.venv,.git,__pycache__,.DS_Store"
    # 用户（login_name）本地数据根目录：OpenHarness 容器内 config/data 挂载源
    local_data_root: Path = Path("/tenants")
    storage_kind: str = "local"
    s3_endpoint: str | None = None
    s3_bucket: str | None = None
    # 收藏产物专用桶（长期保存，不设 ILM 生命周期）。空则派生为
    # ``{s3_bucket}-saved``；local 存储模式无桶概念，收藏落在 artifact/
    # 独立前缀（同样长期保存）。
    saved_bucket: str | None = None
    # 每用户收藏产物数量上限，超出后需取消收藏才能收藏新产物。
    saved_artifacts_limit: int = 50
    s3_region: str | None = None
    s3_access_key: str | None = None
    s3_secret_key: str | None = None

    # ── oh CLI ──
    # 技能统一由 backend 在容器 start() 之前打包注入（见 app/pool/skills.py）。
    skills_root: str = "/skills"
    # 注入 oh 子进程的 API Key（服务端固定注入，非用户控制）
    agent_api_key: SecretStr | None = None
    # 全局 OpenHarness settings.json，每次 spawn 重新读取（不缓存），确保密钥轮换即时生效
    global_settings_path: Path = Path.home() / ".openharness" / "settings.json"

    # ── API Key 热更新（内网统一 Key 服务，策略对齐 PPT-Agent）──
    # 默认关闭；只有配置 API_KEY_SERVICE_URL 且显式打开开关才启动拉取任务。
    # 注意：docker-compose.yml / .env.example 使用带下划线的 API_KEY_*，
    # 此处用 AliasChoices 同时兼容 API_KEY_*、APIKEY_* 与字段名本身。
    apikey_hot_update_enabled: bool = Field(default=False, validation_alias=AliasChoices("API_KEY_HOT_UPDATE_ENABLED", "APIKEY_HOT_UPDATE_ENABLED", "apikey_hot_update_enabled"))
    apikey_service_url: str = Field(default="", validation_alias=AliasChoices("API_KEY_SERVICE_URL", "APIKEY_SERVICE_URL", "apikey_service_url"))
    # 手动刷新/状态接口的令牌；留空 = 内网开放（沿用模型配置接口的约定）
    apikey_admin_token: str = Field(default="", validation_alias=AliasChoices("API_KEY_ADMIN_TOKEN", "APIKEY_ADMIN_TOKEN", "apikey_admin_token"))
    # 成功拉取后的刷新间隔 / 失败后的起始重试间隔（秒，失败指数退避）
    apikey_update_interval: int = Field(default=1500, validation_alias=AliasChoices("API_KEY_UPDATE_INTERVAL", "APIKEY_UPDATE_INTERVAL", "apikey_update_interval"))
    apikey_retry_interval: int = Field(default=60, validation_alias=AliasChoices("API_KEY_RETRY_INTERVAL", "APIKEY_RETRY_INTERVAL", "apikey_retry_interval"))
    # 拉取角色：单实例部署默认本机拉取；多实例时只让一台设为 true
    apikey_primary: bool = Field(default=True, validation_alias=AliasChoices("API_KEY_PRIMARY", "APIKEY_PRIMARY", "apikey_primary"))
    # 目标模型名（逗号分隔，支持 MODELS 里的逗号分组名）；空 = 全部模型
    apikey_models: str = Field(default="", validation_alias=AliasChoices("API_KEY_MODELS", "APIKEY_MODELS", "apikey_models"))

    # ── 会话生命周期 ──
    # 零 WebSocket 连接后的重连宽限期（秒），超时后驱逐到 COLD。
    # 前端离开页面（回到首页 / 切走 / 关闭页）会主动 deactivate（立即释放），
    # 本值仅作兜底（直接关标签页 / 断网 / 前端失效）：宽限内若有新 WS 回连
    # （刷新/短暂抖动，通常 1~2s）则取消驱逐、无感续接。到点仍无人回连时：
    # - 会话空闲 → 驱逐释放容器；
    # - 本轮仍在生成 → 默认保持后台继续（detached_turn_keep_running），
    #   跑完后走同一宽限期回收；设为 False 则恢复「立即中断」旧语义。
    # 8s 足够覆盖刷新重连，又比旧 60s 更快归还空闲容器。
    idle_grace_seconds: int = 8

    # 关页后若该会话仍有轮次在生成：True（默认）时不再到点中断，让轮次在
    # 后台继续执行到终态（或达到 detached_turn_max_seconds），跑完后再驱逐
    # 释放并发槽位；False 时恢复旧语义（宽限到点即 interrupt + 驱逐）。
    # 部署侧可用同名环境变量随时回退，无需回滚代码。
    detached_turn_keep_running: bool = True
    # 单个后台轮次的最长执行时间（秒）。0（默认）= 不额外限制，仅受
    # turn_timeout_seconds 约束；>0 时到点中断并定格 INTERRUPTED
    # （保留 recovered_context）后驱逐，用于限制容器占用上限。
    detached_turn_max_seconds: int = 0

    # 「页面仍打开但长时间无真实交互」的驱逐阈值（秒）。WS 心跳/连接保持不算
    # 活跃，只有提交消息、审批等真实交互才刷新 last_activity。超时后端主动
    # 通知前端 session_evicted 并释放容器（归还槽位，方便其他用户排队进入）；
    # 前端随后冻结自动重连，用户下次提交时按需 resume 唤醒（冷启动数十秒）。
    # 调小可更快归还容器，但会打断「正在阅读长输出 / 长时间思考」的用户。
    # 计时从「轮次结束」起算（输出期间 busy 不驱逐）；当前 300s（5 分钟）。
    no_activity_evict_seconds: int = 300
    # 会话总生存期上限（秒），超时过期
    session_ttl_seconds: int = 86400
    # 单轮 turn 超时（秒），超时杀掉进程组
    turn_timeout_seconds: int = 900
    # 单会话最大 turn 数，超出拒绝新提交。
    # 50（原 200）：轮次表新增 turn_events 工具过程明细后，单会话存储体积
    # 与「历史回显一次拉全」的响应体随轮次线性增长，配合事件裁剪把单会话
    # 事件量压在可控范围（见 recovery_context.TURN_EVENT_MAX_CHARS）。
    max_turns_per_session: int = 50
    # 默认权限策略：full_auto（无值守）/ default（审批需客户端回复）
    permission_policy: str = "full_auto"
    # 未回复审批 / 问题超时（秒）→ 视为拒绝
    approval_timeout_seconds: int = 300
    # 全自动模式（full_auto）下「智能体提问」等待用户作答的上限（秒）。超时
    # 不再按拒绝/轮次失败处理，而是以 question_auto_answer_text 自动作答，
    # 让轮次继续（无值守场景无人可问；空答案会让模型拿到 "(no response)" 空转）。
    # 仅对 modal.kind == "question" 生效，其他审批仍用 approval_timeout_seconds。
    question_auto_answer_seconds: int = 120
    # 全自动模式下提问超时的自动作答文本。oh 的 ask_user_question 入参只有
    # 纯文本 question（无结构化 options / 默认项），平台侧无法识别哪一个是
    # 推荐项，故以「按你推荐的来」授权模型自行决策并继续执行。
    question_auto_answer_text: str = (
        "（用户在 2 分钟内未回复）请按你推荐的默认方案继续执行，"
        "并在本轮回复中简要说明你所做的选择；用户可在后续轮次中纠正。"
    )
    # 模型返回空回复（及同类「模型没吐字」的兜底异常）时的自动催答重试次数
    # （0 = 关闭，直接按失败回报前端）。oh 的空回复分支只丢弃 assistant 消息、
    # 不丢弃用户诉求，进程内存里本轮上下文完好，故平台侧再喂一条短提示即可让
    # 模型在原上下文上重答，而不必把「模型没吐字」当成整轮失败甩给用户。
    # 取 2：单次重试常受上游瞬时抖动影响，多给一次可避开绝大多数中断；每次催答
    # 各带一段独立预算（见 empty_reply_retry_timeout_seconds），最坏额外等待
    # ≈ 2 × 该预算。运维可在 compose 经 EMPTY_REPLY_RETRY_LIMIT 覆盖。
    empty_reply_retry_limit: int = 2
    # 催答后重答的等待上限（秒）。催答是一次新的 submit_line，等价于给本轮
    # 补一段独立预算，避免长回答被原 deadline 掐断。
    empty_reply_retry_timeout_seconds: int = 300
    # 单条 oh 行的 line_complete 排空上限（秒）。空回复催答前先等失败行
    # 收尾，避免旧行的 line_complete 被当前轮次消费；超时按协议失配处理
    # （杀进程 + 重建），不再向未收尾的进程提交新行。
    line_complete_drain_seconds: int = 15
    # 会话重度降级后的重连截止窗口（秒），超时即彻底关闭 WS（SS-11）
    session_dead_seconds: int = 60
    # 会话恢复最大重试次数
    recovery_max_retries: int = 3
    # 会话恢复重试间隔（秒）
    recovery_retry_delay_seconds: float = 2.0
    # 轮内「中断后进程重建」（stream_turn 的 _interrupt_reset_pending 分支）连续
    # 失败上限：达到即判定快照不可恢复，不再反复重建，直接引导用户开启新会话
    # （打破 提交→重建失败→重连→再失败 的死循环）。区别于 recovery_max_retries
    # （单次 WS 重连时 create_session_from_existing 的带间隔重试，属连接层）。
    resume_failure_limit: int = 2
    # 全站统计（GET /v1/stats/all）的管理员登录名白名单（逗号分隔）。
    # 该端点返回全站用户的 login_name / 姓名 / 作品数，属管理视角数据；
    # **默认为空 = 无人可读**（默认拒绝），避免任一登录用户枚举全站产量。
    admin_login_names: str = ""

    # ── 分模块统计（module-usage-stats）──
    # 统计模块白名单（逗号分隔的 session_type 值）：埋点入口
    # （POST /v1/stats/module-access）与聚合读取（/v1/stats/overview、
    # /v1/stats/daily）只统计 / 只接受列表内的模块，未列入的模块完全不
    # 参与统计（含 totals 跨模块去重）。仅接受 SessionType 合法值：
    # 非法项忽略并告警；全部非法时回退默认统计模块。
    # 生成专区与编辑专区是两个独立模块，各自一条统计口径。
    stats_modules: str = (
        "design-taste-frontend,design-taste-frontend-edit,drawio-skill,hyperframes"
    )

    # ── 会话日志流 ──
    # 每会话内存日志队列上限（近似 maxlen）
    log_stream_maxlen: int = 5000
    # 会话日志文件保留天数（data/logs/*.log）：超过该天数未更新的定期自动删除
    # （0/负值 = 不清理）。日志仅供事后排查，会话关闭时文件保留不随删除。
    log_retention_days: int = 7
    # 单个后端事件有效载荷最大字节数（超大的拒绝解析）
    backend_event_max_bytes: int = 1048576

    # ── API / 认证 ──
    # 服务端口由 uvicorn 启动器控制（compose entrypoint：8001，单 worker）。
    # 无 API Key 认证；用户身份由前端通过
    # X-User-Login-Name 头传递（GUIP SDK 或 URL ?User=xxx）。

    # ── 每用户配额（配置名沿用历史 "tenant" 前缀，维度实为 login_name）──
    # 每个登录名最大并发活跃会话数，默认 1（一个用户同时只有一个活跃会话）
    tenant_max_concurrent: int = 1
    # 每个登录名每天最大创建会话数
    tenant_max_daily: int = 200

    # ── 会话存档 MinIO ──
    # MinIO 是会话持久化的唯一权威源：容器释放时工作区快照上传，
    # 下次激活时下载恢复（见 app/pool/agent.py / app/store/session.py）。
    # S3 兼容端点 host:port（无协议前缀），未设置禁用会话存档
    minio_endpoint: str | None = None
    minio_access_key: SecretStr | None = None
    minio_secret_key: SecretStr | None = None
    # MinIO 客户端 TLS 开关（compose 内部为 HTTP）
    minio_secure: bool = False

    # ── 预暖容器池（唯一运行模式）──
    # 会话容器镜像（池容器由它创建，绝不重建）
    session_image: str = "design-agent-platform:latest"
    # 预暖容器数量，最大并发活跃会话数等于池大小
    warm_pool_size: int = 3
    # 容器所属 Docker 网络（须与 compose 项目网络名一致：{project}_default）
    warm_pool_network: str = "design-agent-platform_default"
    # 容器名称前缀（生成 oh-pool-0 .. oh-pool-{N-1}）
    warm_pool_container_prefix: str = "oh-pool"
    # Pool Agent 控制 API 起始端口（槽位 N → 9000 + N）
    warm_pool_control_port_base: int = 9000
    # Pool Agent WebSocket 起始端口（槽位 N → 9200 + N）
    warm_pool_ws_port_base: int = 9200
    # 会话存档 MinIO Bucket（会话持久化唯一权威源）
    session_minio_bucket: str = "design-agent"
    # 会话存档 MinIO 前缀（空 = 直接为 {login_name}/{session_id}/）
    session_minio_prefix: str = ""
    # 会话存档保留天数：通过 MinIO 生命周期规则（ILM）自动清理，超期对象
    # （项目产物 / 需求文档 / 会话快照 / 元数据）过期删除，实现一月一清。
    # 0 = 不设置生命周期规则（永久保留，需自行清理）。
    session_archive_retention_days: int = 30
    # 每容器资源限额
    container_mem_limit: str = "4g"
    container_cpus: float = 2.0
    container_pids_limit: int = 512
    # 默认 cap_drop=ALL。仅当 Chrome 需要某些内核能力且不可单独添加时改为 False
    container_cap_drop: bool = True
    # 每会话容器挂载绑定（source:dest[:mode]，逗号分隔）。
    # 设计原则：容器内一切运行态数据（工作区 /root/.openharness 配置 / 视频产物）
    # 均不映射到卷或宿主机——会话持久化唯一权威源是 MinIO 存档，容器重建即干净；
    # 网关配置由 pool_agent 启动时用环境变量生成 settings.json（见 app/pool/agent.py）。
    # 仅保留 backend 源码挂载（由 manager._create_container 附加）。
    container_binds: str = ""
    # Docker API 端点（未设置时使用 aiodocker 默认 Unix socket）
    docker_host: str | None = None
    # 宿主机技能目录（可选，可留空）。留空时后端启动自动从自身容器的
    # bind 挂载反查 compose 解析出的宿主绝对路径（见 WarmPool._discover_host_dirs），
    # 无需在 .env 写绝对路径。非空时挂载到池容器 /skills:ro（保留向后兼容；
    # 当前技能分发已统一由 backend 侧 put_archive 注入，见 app/pool/skills.py）。
    host_skills_dir: str = ""
    # 宿主机后端源码目录（可选，可留空）。留空时同样自动发现；非空时以只读
    # 方式挂载到池容器 /opt/design-agent-backend:ro，覆盖镜像内可能过期的代码。
    host_backend_dir: str = ""

    # ── 池调度 ──
    # FIFO 准入队列上限，0 关闭排队（全满 → 503 快速失败）
    pool_queue_size: int = 32
    # 排队最大等待秒数，超时 → 503 + Retry-After
    pool_queue_timeout: float = 15.0

    # ── 模型网关（OpenAI 兼容 / 自建代理）──
    # 模型注册表（MODELS，JSON 数组）为唯一配置源：每个模型可配置独立
    # base_url / api_key / api_format。不同模型可共用同一 URL（同一网关多模型），
    # 也可各自独立指向不同提供商（如 DeepSeek 与 GLM 官方 API）。
    # name 支持逗号分隔多个模型名（同一网关模型写一个条目，自动展开，并自动
    # 进入 oh 的 allowed_models）；省略 base_url / api_key 的条目自动继承
    # "默认网关"（第一个带 base_url 的条目）。模型下拉与 --model 注入均按此表路由。
    # 例：[{"name":"deepseek-v4-flash,deepseek-v4-pro","base_url":"https://api.deepseek.com","api_key":"sk-xxx"}]
    models: list[ModelEntry] = Field(default_factory=list)

    @field_validator("models", mode="before")
    @classmethod
    def _empty_models_env(cls, v: Any) -> Any:
        """MODELS 环境变量为空字符串（如 .env 里 `MODELS=`）时兜底为 []。"""
        if isinstance(v, str) and not v.strip():
            return []
        return v

    # 多模态 vision 模型（图片解析）。平台级旁路配置，与 MODELS、前端模型
    # 选择无关，也不下发前端。主模型不能读图时由它把图片转成文字。
    # 由 manager 注入池容器 Env，最终写入容器 settings.json 的 vision 块；
    # api_key 不单独配置，oh 每次调用实时读取主模型当前凭据。
    vision_model: str = ""
    vision_base_url: str = ""

    # --- CORS ---
    cors_origins: str = ""

    # ── 统计白名单辅助 ──

    @property
    def stats_module_types(self) -> tuple[str, ...]:
        """解析后的统计模块白名单（去空白、去重、保序）。

        逐项校验必须是 SessionType 合法值：非法项忽略并告警（配置打错字
        不至于让整个统计失效）；全部非法时回退默认三设计模块。
        每次调用实时读取字段，便于单测 monkeypatch 覆盖。
        """
        from app.db.models import SessionType  # 局部导入避免配置层反向依赖模型层

        valid = {m.value for m in SessionType}
        out: list[str] = []
        for raw in self.stats_modules.split(","):
            name = raw.strip()
            if not name:
                continue
            if name not in valid:
                logger.warning(
                    "STATS_MODULES 含非法 session_type=%s（忽略，合法值见 SessionType）", name
                )
                continue
            if name not in out:
                out.append(name)
        if not out:
            logger.warning("STATS_MODULES 解析结果为空，回退默认统计模块")
            return (
                "design-taste-frontend",
                "design-taste-frontend-edit",
                "drawio-skill",
                "hyperframes",
            )
        return tuple(out)

    # ── 模型网关辅助 ──

    @property
    def effective_models(self) -> list[ModelEntry]:
        """解析后的模型注册表：

        1. 省略 base_url/api_key/api_format 的条目自动继承"默认网关"（注册表
           中第一个带 base_url 的条目）的对应值；
        2. name 支持逗号分隔多个模型名（同一网关多模型写一个条目），自动
           展开为独立条目。

        这样同网关多模型只需写一组网关字段；容器兜底 env、model-types 列表、
        按 --model 注入与 oh 的 allowed_models（MODEL_OPTIONS 推导）均拿到
        展开后的完整条目。
        """
        entries = list(self.models)
        if not entries:
            return []
        gateway = next((e for e in entries if e.base_url), entries[0])
        expanded: list[ModelEntry] = []
        for e in entries:
            names = [n.strip() for n in e.name.split(",") if n.strip()]
            raw_display = [d.strip() for d in e.display_name.split(",")] if e.display_name else []
            for idx, name in enumerate(names):
                if len(names) == 1:
                    display = e.display_name.strip()
                elif len(raw_display) == len(names):
                    display = raw_display[idx]
                else:
                    display = ""
                expanded.append(
                    e.model_copy(
                        update={
                            "name": name,
                            "display_name": display,
                            "base_url": e.base_url or gateway.base_url,
                            "api_key": e.api_key or gateway.api_key,
                            "api_format": e.api_format or gateway.api_format,
                        }
                    )
                )
        return expanded

    def models_for_session_type(self, session_type: str | None = None) -> list[ModelEntry]:
        """按 session_type 过滤可用模型；未指定 session_type 返回全量。

        条目的 session_types 为空时视为所有界面通用；若按 session_type 过滤后
        无任何条目（避免误配导致某界面无模型可用），回退返回全量。
        """
        entries = self.effective_models
        if not session_type or not entries:
            return entries
        st = getattr(session_type, "value", session_type)
        filtered = [
            e for e in entries
            if not e.session_types or st in e.session_types
        ]
        return filtered or entries

    def get_model(self, name: str, session_type: str | None = None) -> ModelEntry | None:
        """按模型名（--model 取值）查询注册表条目；指定 session_type 时仅在该界面可用集合内匹配。"""
        for entry in self.models_for_session_type(session_type):
            if entry.name == name:
                return entry
        return None

    def resolve_model_name(
        self, recorded: str | None, session_type: str | None = None
    ) -> str | None:
        """把会话记录里的模型名规范化为「当前注册表内可取用」的名字。

        产品口径：MODELS 注册表是模型唯一事实源 —— **不沿用历史会话记录的模型**。
        指定 session_type 时只在当前界面允许的模型集合内校验，未命中则回落到
        该界面允许列表的首项（使生成与编辑界面可各自拥有独立默认模型）。
        """
        entries = self.models_for_session_type(session_type)
        if not entries:
            return recorded
        if recorded and any(e.name == recorded for e in entries):
            return recorded
        return entries[0].name

    def apikey_target_names(self) -> list[str]:
        """热更新覆盖的模型名（展开 MODELS 里的逗号分组）。

        未配置 API_KEY_MODELS 时返回全部模型；配置了分组名（如
        ``deepseek-v4-flash,deepseek-v4-pro``）时也展开为单个模型名，
        便于逐槽位下发到池容器。
        """
        raw = [m.strip() for m in self.apikey_models.split(",") if m.strip()]
        names = [e.name for e in self.effective_models]
        if not raw:
            return names
        return [
            name
            for name in names
            if name in raw or any(name in group.split(",") for group in raw)
        ]

    def apply_api_key(self, api_key: str, models: Iterable[str] = ()) -> list[str]:
        """把新 Key 写入进程内 MODELS 注册表与 CLI 注入值，返回受影响模型名。

        MODELS 是后端唯一事实源：改动后新激活的会话拿到新 Key；已运行的池容器
        还需由 apikey_updater 经控制端点推送（文件由 oh resolver 实时重读）。
        """
        key = (api_key or "").strip()
        if not key:
            return []
        wanted = {str(m).strip() for m in models if str(m).strip()}
        changed: list[str] = []
        for entry in self.models:
            names = [n.strip() for n in entry.name.split(",") if n.strip()]
            if wanted and not any(name in wanted for name in names):
                continue
            entry.api_key = key
            changed.extend(names)
        if changed:
            self.agent_api_key = SecretStr(key)
        return list(dict.fromkeys(changed))

    def model_gateways_payload(self) -> list[dict[str, str]]:
        """全量模型网关注册表（下发到池容器，容器据此写 settings.json / 凭据）。

        MODELS 是网关的唯一配置源：注册表非空时 backend 把全量条目下发到池容器，
        容器按目标模型写 settings.json（profile 的 base_url/api_format）与
        credentials.json；运行时切换只需通知容器重写文件再下发 /model，由 oh
        在进程内重建 API 客户端（见 app/pool/agent.py::_write_oh_settings）——
        跨网关与同网关切换因此走同一条路径，不需要 teardown + rehydrate。

        含 name/base_url/api_key/api_format。未配置网关的条目（base_url 为空或
        含 TODO）照样下发，由容器侧跳过其网关字段——保证容器与 backend 对
        「有哪些模型」（allowed_models / 模型下拉）的认知始终一致。
        """
        return [
            {
                "name": e.name,
                "base_url": e.base_url or "",
                "api_key": e.api_key or "",
                "api_format": e.api_format or "openai",
            }
            for e in self.effective_models
        ]


settings = Settings()
