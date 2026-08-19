"""应用配置 —— 基于 pydantic-settings。

遵循 service/app/config.py 约定（无前缀，环境变量名 = 字段名大写，
如 db_url → DB_URL；SecretStr agent_api_key），
并增加会话生命周期、预暖池、MinIO 存档等模块专属配置。
"""

from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    base_url: str = ""
    api_key: str = ""
    api_format: str = "openai"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ── 数据库 ──
    db_url: str = "postgresql+asyncpg://localhost:5432/oh"
    db_sync_url: str = "postgresql+psycopg://localhost:5432/oh"
    db_migration_url: str = "postgresql+asyncpg://localhost:5432/oh"

    # ── 存储 ──
    video_dir: Path = Path("/var/openharness/videos")
    workspace_root: Path = Path("/workspaces")
    # 工作区同步忽略模式（逗号分隔），注入预暖池容器作为 WORKSPACE_SYNC_IGNORE
    workspace_sync_ignore: str = "node_modules,.venv,.git,__pycache__,.DS_Store"
    # 用户（login_name）本地数据根目录：OpenHarness 容器内 config/data 挂载源
    local_data_root: Path = Path("/tenants")
    storage_kind: str = "local"
    s3_endpoint: str | None = None
    s3_bucket: str | None = None
    s3_region: str | None = None
    s3_access_key: str | None = None
    s3_secret_key: str | None = None

    # ── oh CLI ──
    openharness_bin: str = "/root/.local/bin/oh"
    skills_root: str = "/skills"
    headless_shell_path: str = "/opt/chrome-headless-shell-linux64/chrome-headless-shell"
    # 注入 oh 子进程的 API Key（服务端固定注入，非用户控制）
    agent_api_key: SecretStr | None = None
    # 全局 OpenHarness settings.json，每次 spawn 重新读取（不缓存），确保密钥轮换即时生效
    global_settings_path: Path = Path.home() / ".openharness" / "settings.json"

    # ── 会话生命周期 ──
    # 节点最大活跃会话数
    max_live_sessions: int = 16
    # 零 WebSocket 连接后的空闲宽限期（秒），超时后驱逐到 COLD。
    # 默认退出会话即释放容器（方便其他用户排队进入）：前端离开页面会主动
    # deactivate（立即释放），本值仅作兜底（直接关标签页 / 断网 / 前端失效）。
    # 60s 对页面刷新重连（1~2s）足够安全。
    idle_grace_seconds: int = 60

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
    # 单会话最大 turn 数，超出拒绝新提交
    max_turns_per_session: int = 200
    # 默认权限策略：full_auto（无值守）/ default（审批需客户端回复）
    permission_policy: str = "full_auto"
    # 未回复审批 / 问题超时（秒）→ 视为拒绝
    approval_timeout_seconds: int = 300
    # 会话重度降级后的重连截止窗口（秒），超时即彻底关闭 WS（SS-11）
    session_dead_seconds: int = 60
    # 会话恢复最大重试次数
    recovery_max_retries: int = 3
    # 会话恢复重试间隔（秒）
    recovery_retry_delay_seconds: float = 2.0

    # ── 会话日志流 ──
    # 每会话内存日志队列上限（近似 maxlen）
    log_stream_maxlen: int = 5000
    # 单个后端事件有效载荷最大字节数（超大的拒绝解析）
    backend_event_max_bytes: int = 1048576

    # ── API ──
    api_host: str = "0.0.0.0"
    api_port: int = 8001
    api_workers: int = 1

    # ── 认证已移除 ──
    # 不再需要 API Key 认证。用户身份由前端通过
    # X-User-Login-Name 头传递（GUIP SDK 或 URL ?User=xxx）。

    # ── 限流 ──
    rate_limit_capacity: int = 10
    rate_limit_refill: float = 1.0
    # 允许设置 X-Forwarded-For 的可信代理 IP 列表（逗号分隔）。空值 = 永不信任 XFF
    trusted_proxy: str = ""

    # ── 租户配额 ──
    # 每租户最大并发活跃会话数，默认 1（一个用户同时只有一个活跃会话）
    tenant_max_concurrent: int = 1
    # 每租户每天最大创建会话数
    tenant_max_daily: int = 200

    # ── 租户数据（MinIO 权威数据源 + 本地暂存）──
    # S3 兼容端点 host:port（无协议前缀），未设置禁用租户暂存
    minio_endpoint: str | None = None
    minio_access_key: SecretStr | None = None
    minio_secret_key: SecretStr | None = None
    # 租户数据 Bucket（统一存储：会话 + 用户配置）
    minio_bucket: str = "design-agent"
    # MinIO 客户端 TLS 开关（compose 内部为 HTTP）
    minio_secure: bool = False
    # 节点本地可丢弃暂存根目录
    tenants_root: Path = Path("/tenants")

    # MinIO 公网端点（用于预签名下载），未设置时后端流式回传
    s3_public_endpoint: str | None = None

    # ── 后端运行时 ──
    # 会话运行时模式：process（默认）/ container / warm_pool
    session_runtime: str = "warm_pool"
    # 会话容器镜像
    session_image: str = "design-agent-platform:latest"

    # ── 预暖容器池（session_runtime = warm_pool）──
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
    # 会话存档 MinIO Bucket（与 minio_bucket 统一为 design-agent）
    session_minio_bucket: str = "design-agent"
    # 会话存档 MinIO 前缀（空 = 直接为 {login_name}/{session_id}/）
    session_minio_prefix: str = ""
    # 每容器资源限额
    container_mem_limit: str = "2g"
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
    # 无需在 .env 写绝对路径。非空时挂载到池容器 /skills:ro 覆盖镜像内置快照，
    # 更新宿主机 skills/ 即时生效（oh-wrapper.sh / pool_agent 每次启动从此源
    # 分发到各技能目录）。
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

    # --- CORS ---
    cors_origins: str = ""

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
            for name in names:
                expanded.append(
                    e.model_copy(
                        update={
                            "name": name,
                            "base_url": e.base_url or gateway.base_url,
                            "api_key": e.api_key or gateway.api_key,
                            "api_format": e.api_format or gateway.api_format,
                        }
                    )
                )
        return expanded

    def get_model(self, name: str) -> ModelEntry | None:
        """按模型名（--model 取值）查询注册表条目；不存在返回 None。"""
        for entry in self.effective_models:
            if entry.name == name:
                return entry
        return None

    @property
    def default_model_entry(self) -> ModelEntry | None:
        """默认模型条目：注册表首个条目（容器级后备网关用）。"""
        entries = self.effective_models
        return entries[0] if entries else None


settings = Settings()
