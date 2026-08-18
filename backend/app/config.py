"""应用配置 —— 基于 pydantic-settings。

遵循 service/app/config.py 约定（无前缀，环境变量名 = 字段名大写，
如 db_url → DB_URL；SecretStr agent_api_key），
并增加会话生命周期、预暖池、MinIO 存档等模块专属配置。
"""

from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    # 宿主机技能目录（绝对路径，compose 注入）。非空时挂载到池容器
    # /opt/oh-skills-builtin:ro 覆盖镜像内置快照，更新宿主机 skills/ 即时生效
    #（oh-wrapper.sh 每次启动从此源复制到各技能目录）。
    host_skills_dir: str = ""
    # 宿主机后端源码目录（绝对路径，compose 注入）。非空时以只读方式挂载到
    # 池容器 /opt/design-agent-backend:ro，覆盖镜像内可能过期的代码。
    host_backend_dir: str = ""

    # ── 池调度 ──
    # FIFO 准入队列上限，0 关闭排队（全满 → 503 快速失败）
    pool_queue_size: int = 32
    # 排队最大等待秒数，超时 → 503 + Retry-After
    pool_queue_timeout: float = 15.0

    # ── 模型网关（自建 / OpenAI 兼容代理）──
    # 统一经一个 OpenAI 兼容网关出模型，网关按模型名路由到具体后端。
    # 多个模型共用同一套 base_url + api_key，仅 --model 名称不同。
    # 占位：请将实际值写入 .env（或其它注入方式），此处仅为默认值占位。
    model_base_url: str = "https://MODEL-GATEWAY-ENDPOINT/v1"  # TODO: 填网关地址
    model_api_key: str = "MODEL_API_KEY_PLACEHOLDER"           # TODO: 填共用 API Key
    model_api_format: str = "openai"  # oh --api-format：openai（OpenAI 兼容网关）
    # 前端模型下拉的可选项（模型名，对应 --model 取值）。
    # 网关按此名字路由到具体模型；默认与 .env 的 MODEL_OPTIONS 保持一致。
    model_options: str = "deepseek-v4-flash,deepseek-v4-pro"

    # --- CORS ---
    cors_origins: str = ""


settings = Settings()
