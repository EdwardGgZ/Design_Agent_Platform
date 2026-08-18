<!-- 最后更新：2026-08-07 -->

# Design Agent Backend

一个有状态、多轮次的交互式会话服务，将原生 `oh --backend-only` 行协议桥接为
WebSocket/REST 网关。与现有的 `service/`（视频任务）后端互为兄弟服务——两者
并列运行在同一个 nginx 之后，按路径路由。

支持的三种设计技能（按 `session_type` 自动加载）：
- `design-taste-frontend` — UI 原型设计
- `drawio-skill` — 架构图 / DrawIO 设计
- `hyperframes` — 宣传视频生成

## 功能概览

- 为每个会话派生一个 `oh --backend-only` 子进程（独立进程组，因此崩溃/超时
  只影响该会话自身）。
- 通过 WebSocket 实时向客户端流式推送 `assistant_delta` / `tool_*` /
  `turn_complete` 事件。
- 保留多轮上下文（每个会话一个长生命周期进程），并通过 `oh --resume` 在空闲
  驱逐/重连后恢复（LIVE ⇄ IDLE → COLD → resume → LIVE）。
- 按轮次登记产物（视频/文件），并以 HTTP Range 方式提供下载。
- 将会话工作目录增量归档到 MinIO（turn-complete / evict / close 时机），并
  暴露只读的工作目录文件列表 + 下载端点
  （`/v1/sessions/{sid}/workspace/files`，支持 live 或 archive 数据源）。
- 多节点亲和：Redis 路由表 + 透明反向代理转发，使会话始终固定在其所属节点上。
- 预暖容器池：容器级会话隔离（`warm_pool` 运行时），启动亚秒级、崩溃完全隔离。

## 架构（协议桥）

```
client ──WS──▶ gateway ──stdin (bare JSON)──▶ oh --backend-only
        ◀──WS──        ◀──stdout (OHJSON: lines)──
```

适配器剥离 `OHJSON:` 前缀，将事件解析为宽松的 Pydantic 模型（未知类型原样
转发，绝不丢弃），并把客户端操作编码为裸 JSON 的 `FrontendRequest` 行。
详见 `app/core/protocol.py` 和 `app/core/adapter.py`。

## 目录结构

```
session-service/
├── app/
│   ├── config.py            # OH_ 前缀环境变量配置（pydantic-settings）
│   ├── db.py                # 异步 engine + session 工厂（可重新配置）
│   ├── models.py            # ORM 模型：conversations / conversation_turns / turn_artifacts / api_keys
│   ├── schemas.py           # Pydantic 请求/响应 Schema
│   ├── security.py          # extra_args 白名单 + 取值校验
│   ├── ratelimit.py         # Redis 滑动窗口限流（fail-open）
│   ├── main.py              # FastAPI 应用 + 统一认证中间件 + 启动清理
│   ├── deps.py              # 依赖注入（GUIP 用户身份提取 + 操作者上下文）
│   ├── core/                # 核心协议层
│   │   ├── protocol.py      # oh 原生协议模型（BackendEvent / FrontendRequest）
│   │   ├── adapter.py       # 子进程行流 ↔ 类型化事件队列桥接
│   │   ├── artifacts.py     # 按轮产物定位（MP4 / ffprobe 元数据探测）
│   │   └── credentials.py   # LLM 凭证解析（每次 spawn 即时读取，不缓存）
│   ├── routers/             # HTTP/WS 路由
│   │   ├── sessions.py      # /v1/sessions REST CRUD + 产物/工作空间文件
│   │   ├── ws.py            # /v1/sessions/{sid}/ws WebSocket 流式端点
│   │   └── health.py        # /healthz + /readyz 探针（DB + Redis 检查）
│   ├── session/             # 会话编排核心
│   │   ├── supervisor.py    # SessionSupervisor — 会话生命周期编排器
│   │   ├── lifecycle.py     # 会话状态机（CREATING → LIVE ⇄ IDLE → COLD → …）
│   │   ├── recovery.py      # 重启恢复决策（COLD 再注水 / 重建）
│   │   ├── registry.py      # Redis 多节点会话路由注册表
│   │   ├── proxy.py         # WebSocket 多节点透明反代
│   │   └── logs.py          # Redis Stream 日志流
│   ├── pool/                # 预暖容器池
│   │   ├── admission.py     # ContainerPool — 槽位准入 + FIFO 排队
│   │   ├── manager.py       # WarmPool — 预暖容器生命周期管理
│   │   ├── agent.py         # PoolAgent — 容器内 oh 进程 + MinIO 归档
│   │   └── bridge.py        # WarmPoolBackend — WS stdin/stdout 桥接
│   ├── runtime/             # 后端运行时抽象
│   │   ├── factory.py       # BackendRuntime 协议 + make_backend 工厂
│   │   ├── process.py       # OhBackendProcess — 子进程模式（默认）
│   │   └── container.py     # OhBackendContainer — 一次性 Docker 容器模式
│   ├── store/               # 持久化存储层
│   │   ├── session.py       # 会话归档（元数据 + 轮次 + 产物）
│   │   └── workspace.py     # 工作空间增量同步（去抖 + LWW 冲突解决）
│   ├── plugins/             # 技能插件（模块化架构）
│   │   ├── registry.py       # 技能注册表（配置 + 归档器映射）
│   │   ├── identity.py       # 共享身份护栏模板
│   │   ├── base.py           # SkillConfig / SkillInfo 协议
│   │   └── <skill>/          # 各技能自包含：archiver + prompts + router
│   │       ├── frontend/     # design-taste-frontend — 全工程 tar.gz
│   │       ├── drawio/       # drawio-skill — .drawio / .png / .svg
│   │       └── hyperframes/  # hyperframes — videos/ zip
│   ├── storage/             # 产物存储（本地 + S3）
│   └── observability/       # structlog + Prometheus + OpenTelemetry
├── scripts/                 # 运维与测试辅助脚本
│   ├── oh_backend_stub.py   # 离线 OHJSON 桩（无需 LLM key，测试用）
│   ├── contract_smoke.py    # 针对真实 oh --backend-only 的契约检查
│   ├── ws_e2e_driver.py     # WebSocket 端到端测试驱动
│   ├── manage_api_keys.py   # API Key 管理 CLI（create / list / revoke）
│   └── purge_workspace_archives.py  # 过期工作空间归档清理
├── tests/                   # 共 34 个测试文件（协约、生命周期、WS、安全、池、存储……）
└── pyproject.toml
```

## 双后端部署

视频服务（`service/`）与本会话服务作为独立进程运行，共享同一套
Postgres + Redis + workspaces 卷：

| 路径 | 后端 | 端口 |
|------|---------|------|
| `/v1/videos/**`、`/healthz` | `service/`（api） | 8000 |
| `/v1/sessions/**`（REST + WS） | `session-service/`（session） | 8001 |

nginx（`web/nginx.conf.template`）按路径路由，并为
`/v1/sessions/{sid}/ws` 升级 WS 握手。会话服务的 Redis 使用 **db=1**，以避免
与视频服务的键空间（db=0）冲突。

## 运行方式

```bash
# 构建镜像
docker build -t session-service:latest .

# 运行完整测试套件（离线，使用 oh 后端桩）
pytest -v

# 针对真实 oh --backend-only 的契约冒烟（需要 API key）
ANTHROPIC_API_KEY=sk-... python scripts/contract_smoke.py

# 完整栈（视频 + 会话 + web）
docker compose up
```

## 关键设计决策

- **不使用 `lease_token`**：会话是有状态且不可重放的（不同于视频服务的
  无状态重放机制）。
- **`session_id` 在派生前由 `cwd` 推导**（`{cwd.name}-{sha1(resolve(cwd))[:12]}`），
  因此即使没有收到 `state_snapshot` 事件，resume 也能正常工作。
- **单写者**：每个会话最多同时一个轮次；并发 `submit` 会得到 `busy` 帧
  （WS）或 `409`（REST）。
- **服务端固定 CLI 参数**：`--permission-mode`/`--cwd`/`--api-key`/`--resume`/
  `--backend-only` 始终由服务端注入；调用方提供的 `extra_args` 需通过
  白名单和取值校验（违规返回 422）。
- **双重运行时**：默认 `process` 模式为一个会话派生一个子进程；`container`
  模式（`SESSION_RUNTIME=container`）通过 docker attach 流桥接进一次性
  容器，提供进程级隔离和资源限制。

## 生产部署注意事项（安全）

- **每进程始终只允许单 worker**：`SessionSupervisor` /
  `ContainerPool` / `SessionRegistry` 是进程内单例，持有存活的子进程/容器句柄、
  准入队列和审批 future。若 `API_WORKERS != 1`，服务会在启动时快速失败。
  水平扩容只能通过运行更多*节点*（`NODE_ID` + Redis 路由表），绝不能
  增加 uvicorn worker 数量。
- **多节点代理走的是明文 `ws://`**：网关节点之间的透明 WS 反向代理
  （`app/session/proxy.py`）在未加密的 `ws://` 上转发客户端流。节点间
  流量必须保持在可信/加密的内部网络中（compose
  网络、VPC、WireGuard/mTLS mesh）——绝不能跨公网传输。
- **端口绑定**：compose 仅将网关发布为 `127.0.0.1:8001`；外部客户端经由
  nginx 前端（`web/`、`design-agent-frontend/`）访问，
  nginx 同时负责 TLS 终结和 WS 握手升级。

## 会话数据隔离

- **以 `login_name` 隔离**：会话的记忆/工作区数据按 `login_name` 存放在本地
  数据根 `LOCAL_DATA_ROOT`（`/tenants`）下的 `{login_name}/{session_id}/`
  目录中，不同用户互不干扰。
- **丢失窗口 SLO**：节点崩溃最多丢失自上次本地持久化（即最后一个已完成
  轮次）以来的记忆增量。
- **每登录名单活跃会话**：`TENANT_MAX_CONCURRENT` 默认为 `1`，配合每登录名
  同步锁可消除前缀上的并发写者；调大该值则意味着接受该登录名数据上的
  last-writer-wins。

## Provider credential 模型（node-level credential gateway）

上游 LLM 的 provider credential（API key）是**节点级资产**，不是租户数据：

- **secret 红线**：credential 绝不进入本地数据根或任何用户 `settings.json`。
  首见登录名时的 seed 是节点全局 `settings.json` 的
  **递归剥离副本**（denylist：`api_key`/`*_key`/`*_token`/`*_secret`/
  `token`/`secret`/`password` 整键删除，`credential_slot` 置 null），保留
  model/base_url/api_format/profiles 等非敏感 provider 配置；全局文件
  缺失/坏 JSON 时退化为 `{}` 并告警。
- **spawn 时 env 注入**：每次派生 `oh --backend-only` 前，网关实时解析
  credential 并以环境变量注入子进程（目标变量名由全局配置的
  `profiles[active_profile].auth_source` 判定：`openai_api_key`→
  `OPENAI_API_KEY`，`anthropic_api_key`→`ANTHROPIC_API_KEY`；回退顶层
  `api_format`）。四级优先级链（逐级 fallback）：

  ```
  PROVIDER_API_KEY（网关级显式覆盖，最高）
    > OPENAI_API_KEY / ANTHROPIC_API_KEY（service 进程 env 同名变量）
    > 全局 settings.json 顶层 api_key（GLOBAL_SETTINGS_PATH）
    > none（不注入 + warning，依赖 oh 自身 env 继承/文件回退）
  ```

- **rotation 免重启**：resolver **无任何缓存**，每次 spawn 都重新读
  `os.environ` 与全局文件；轮换 key 后下一个新会话即生效。注入的
  credential 不可被租户 settings.json 覆盖（seed 物理上不含 credential
  键；`_build_env` 的 overrides 覆盖继承 env）。
- **启动硬失败**：backend 在 `ready` 前退出或超时 ⇒ 会话显式 FAILED
  （可恢复，非砖化）并完整清理，绝不假 LIVE；启动时一次性把残留
  CREATING 行扫为 FAILED（单节点语义）。
- **新增 env**（均可缺省）：`GLOBAL_SETTINGS_PATH`（默认
  `~/.openharness/settings.json`）、`PROVIDER_API_KEY`（默认未设）。
- **存量修复**：历史空 `{}` seed 用一次性脚本修复（默认 dry-run，
  三分类 empty_seed/invalid/ok，仅 empty_seed 会被覆盖）：

  ```bash
  docker compose exec session python \
      /opt/oh-session-service/scripts/repair_settings_seed.py          # dry-run
  docker compose exec session python \
      /opt/oh-session-service/scripts/repair_settings_seed.py --apply  # 落盘
  ```

## 池化准入（WS-D）

每次 create/rehydrate 都要向 `ContainerPool` 申请一个槽位（所有
check-and-claim 步骤都是事件循环原子的）：

1. 租户并发配额（`OH_TENANT_MAX_CONCURRENT`）→ `429`；
2. 节点容量 `OH_MAX_LIVE_SESSIONS`（默认 16）——未满则准入；
3. 已满 ⇒ 将空闲最久的 IDLE 会话驱逐为 COLD 以释放槽位；
4. 无可驱逐 ⇒ 有界 FIFO 等待队列（`OH_POOL_QUEUE_SIZE`，默认 32；
   `OH_POOL_QUEUE_TIMEOUT`，默认 15s）。队列已满或等待超时 ⇒ `503` +
   `Retry-After`；`OH_POOL_QUEUE_SIZE=0` 退化为旧的快速失败 `503`。
   每登录名的队列占用同样受该配额限制。

释放的槽位（退出/销毁/驱逐/派生失败）会唤醒队首。指标：
`oh_pool_backends_live`、`oh_pool_queue_depth`、`oh_pool_queue_wait_seconds`、
`oh_pool_evictions_total`、`oh_pool_admission_rejected_total{reason}`、
`oh_session_create_duration_seconds`。

## 容器运行时与 docker.sock（WS-C）

设置 `OH_SESSION_RUNTIME=container` 后，每个会话运行在一个**一次性**
docker 容器中（镜像 = `OH_SESSION_IMAGE`，即现有主镜像 tag——绝不重建），
通过 docker attach 流桥接。容器带有
`oh.sid`/`oh.login_name`/`oh.node` 标签，以 `cap_drop=ALL`（开关：
`OH_CONTAINER_CAP_DROP`）、`no-new-privileges`、`pids_limit`、内存/CPU 限制
运行且不发布任何端口，用完即强制删除——绝不复用。

> **⚠ docker.sock 等同于 root 权限。** compose 文件仅将
> `/var/run/docker.sock` 挂载进会话网关；任何能访问该 socket 的人都能
> 控制宿主机。请确保网关容器自身不可被不受信任的网络访问，并且为了
> 纵深防御，可将 `OH_DOCKER_HOST` 指向一个仅放行
> `create/start/attach/kill/delete/events/ping` 的
> [docker-socket-proxy](https://github.com/Tecnativa/docker-socket-proxy)
> ——网关不需要其他任何权限。默认的 `process` 运行时完全不使用该 socket。

兄弟容器的挂载来自 `OH_CONTAINER_BINDS`（逗号分隔的
`source:dest[:mode]`，默认为 compose 具名卷对应的
`/workspaces`、`/tenants`、videos 和 `~/.openharness`）。如果部署时将
OpenHarness 源码挂载进网关，必须在此追加等价的*宿主机路径*绑定——
具名卷是在宿主机 dockerd 上解析的，而不是在网关内部。
