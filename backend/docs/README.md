<!-- 最后更新：2026-09-24 -->

# Design Agent Backend

设计智能体平台后端 —— 多技能会话网关（FastAPI）。将原生 `oh --backend-only`
行协议桥接为 WebSocket / REST 服务，为四大设计技能提供有状态、多轮次的
交互式会话：**UI 原型设计**（`design-taste-frontend`）、**DrawIO 架构图**
（`drawio-skill`）、**宣传视频生成**（`hyperframes`）、**MiniMax H3 视频提示词改写**
（`minimax-h3-prompt-writing`，暂无前端路由，供其他前端/后端经 API 调用）。

- 版本：`0.1.0`（`app/main.py`）
- 端口：`8001`（uvicorn 启动器决定，仅容器内网监听，不发布到宿主机）
- 交互式文档：`/docs`（Swagger UI）、`/redoc`、`/openapi.json`（FastAPI 自带）

## 功能概览

- **会话即进程/容器**：每个会话运行在一个独立的预暖容器（`warm_pool`，默认）
  或子进程（`process`）中，崩溃/超时只影响该会话自身。
- **WebSocket 流式交互**：实时推送 `delta` / `tool_start` / `tool_end` /
  `todo` / `approval_request` / `turn_complete` 事件；REST 兜底非流式。
- **多轮上下文**：会话状态机 `creating → live ⇄ idle → cold → resume → live`；
  `cold` 会话经 WS 重连自动 `--resume` 复活（并发重连仅触发一次 resume），
  空闲驱逐 / 后端重启后上下文不丢。
- **MinIO 权威存档**：会话工作区 / 记忆以 `{login_name}/{module}/{session_id}/`
  前缀在 turn 完成、驱逐、关闭时机增量归档（stage-out），创建/恢复前
  stage-in 镜像到节点本地暂存；`module` 为技能模块（模块隔离）。
- **模块隔离与轮次保留**：各技能按 `SkillConfig.workspace_base_name` 划分独立
  模块（`design-workspace` / `drawio-workspace` / `video-workspace` /
  `h3-prompt-workspace`），工作区目录
  （`{WORKSPACE_ROOT}/{module}/{sid}`）与 MinIO 存档 key 均按模块分层；每技能按
  `retain_artifact_turns` 保留最近 N 轮产物（页面/流程图/H3 提示词 10 轮，视频 2 轮），
  超额轮次的 TurnArtifact 与存储对象自动裁剪。
- **预暖容器池（WarmPool）**：服务启动即预热 `WARM_POOL_SIZE` 个容器（默认 3），
  一会话一容器，启动亚秒级、崩溃完全隔离；池内 `pool_agent` 管理 oh 子进程
  生命周期并通过 WS 桥接 stdin/stdout。
- **技能插件化**：`app/plugins/` 下每个技能自包含（archiver + prompts + router），
  通过 `register()` 自动发现注册，新增技能零路由改动。
- **个人空间 API**：产物收藏（引用 + 转存）、用户/站点统计，供前端个人空间聚合。
- **中断恢复上下文（recovered_context）**：中断轮次将平台侧观察到的语义正确事件
  快照落库 `ConversationTurn.recovered_context`；恢复会话时经提示词注入新进程，
  让设计智能体接上上一任务。仅复述已完成内容，避免复用含未闭合工具调用的
  oh 运行时内存触发大模型接口 400。详见 `app/session/recovery_context.py`。
- **单写者**：每个会话同一时刻至多一个轮次；并发提交返回 `busy` 帧（WS）或
  `409`（REST）。
- **身份与隔离**：登录名由前端经 `X-User-Login-Name` 头传递（GUIP SDK 或 URL
  `?User=xxx`），按 `login_name` 隔离会话与产物；头缺失 401。中文姓名 / 机构名
  不能进头（字符集限制），随创建会话 body 落库。

## 架构（协议桥 + 预暖池）

```
client ──WS──▶ gateway ──(WarmPoolBackend)──▶ pool_agent (容器内) ──stdin──▶ oh --backend-only
        ◀──WS──        ◀──WS 桥接──            ◀──stdout (OHJSON)────────
```

- 适配器剥离 `OHJSON:` 前缀，将事件解析为宽松的 Pydantic 模型（未知类型原样
  转发，绝不丢弃），并把客户端操作编码为裸 JSON 的 `FrontendRequest` 行。
  详见 `app/core/protocol.py` 和 `app/core/adapter.py`。
- 预暖容器生命周期：`IDLE → [acquire] → ASSIGNING → ACTIVE → [release] →
  RESETTING → IDLE`。激活时 `pool_agent` 从 MinIO 恢复存档 → 启动 oh；停用时
  保存存档 → 终止 oh → 清理工作区 → 容器复位复用。

## 目录结构

```
backend/
├── app/
│   ├── config.py            # pydantic-settings 配置（无前缀，环境变量名 = 字段名大写）
│   ├── db/                  # 数据库层统一包（SQL：引擎 / 模型 / 初始化 / 会话依赖）
│   │   ├── engine.py        # 异步 engine + SessionLocal 工厂
│   │   ├── models.py        # ORM：conversations / conversation_turns / module_access_*
│   │   ├── init.py          # 启动期幂等建表 + 补时间范围索引（无 Alembic，init_db）
│   │   └── __init__.py      # 统一出口：engine / SessionLocal / get_db / init_db
│   ├── schemas.py           # Pydantic 请求/响应 Schema
│   ├── deps.py              # 依赖注入（X-User-Login-Name 身份提取；DB 会话在 app/db）
│   ├── security.py          # extra_oh_args 白名单 + 取值校验
│   ├── main.py              # FastAPI 应用 + 身份中间件 + 启动/关闭收敛
│   ├── core/                # 协议层
│   │   ├── protocol.py      # oh 原生协议模型（BackendEvent / FrontendRequest）
│   │   ├── adapter.py       # 子进程行流 ↔ 类型化事件队列桥接
│   │   ├── artifacts.py     # 按轮产物定位（MP4 / HTML / SVG / ffprobe 元数据探测）
│   │   └── credentials.py   # LLM 凭证解析（每次 spawn 即时读取，不缓存）
│   ├── session/             # 会话编排核心（supervisor 以 mixin 组合拆分）
│   │   ├── supervisor.py    # SessionSupervisor(TurnHandler) — 会话生命周期编排入口
│   │   ├── turn.py          # TurnHandler — 轮次主流程（stream_turn / 中断 / 审批 / recovered_context 落库）
│   │   ├── live_session.py  # LiveSession — 运行时会话状态（中断重建标记等）
│   │   ├── recovery_context.py # 中断轮次恢复上下文（build / load recovered_context）
│   │   ├── errors.py        # 会话错误类型（SessionBusy / SessionNotFound / BackendCrashed）
│   │   ├── lifecycle.py     # 会话状态机（CREATING → LIVE ⇄ IDLE → COLD → …）
│   │   ├── recovery.py      # 重启恢复决策（COLD 再注水 / 重建）
│   │   ├── logs.py          # 会话日志流（内存环形队列）
│   │   └── session_log.py   # 会话级日志记录
│   ├── pool/                # 预暖容器池
│   │   ├── admission.py     # ContainerPool — 槽位准入 + FIFO 排队
│   │   ├── manager.py       # WarmPool — 预暖容器生命周期管理
│   │   ├── agent.py         # PoolAgent — 容器内 oh 进程 + MinIO 归档
│   │   └── bridge.py        # WarmPoolBackend — WS stdin/stdout 桥接
│   ├── runtime/             # 后端运行时抽象
│   │   ├── factory.py       # BackendRuntime 协议 + make_backend 工厂
│   │   ├── factory.py       # BackendRuntime 协议 + make_backend 工厂 + 公共符号
│   │   └── container.py     # OhBackendContainer — 一次性 Docker 容器模式
│   ├── plugins/             # 技能插件（模块化架构）
│   │   ├── registry.py      # 技能注册表（配置 + 归档器 + 路由映射）
│   │   ├── base.py          # SkillConfig / SkillInfo 协议
│   │   └── <skill>/         # 各技能自包含：archiver + prompts + router + schemas
│   │       ├── frontend/    # design-taste-frontend — 全工程 tar.gz 归档
│   │       ├── drawio/      # drawio-skill — .drawio / .png / .svg 归档
│   │       ├── hyperframes/ # hyperframes — videos/ zip 归档
│   │       └── minimax_h3_prompt_writing/ # minimax-h3-prompt-writing — 全工作目录 tar.gz 归档
│   ├── routers/             # HTTP/WS 路由
│   │   ├── sessions.py      # /v1/sessions REST CRUD + turns + artifacts + workspace
│   │   ├── ws.py            # WS /v1/sessions/{sid}/ws 流式端点
│   │   ├── saved_artifacts.py  # /v1 收藏 + 统计（个人空间）
│   │   └── health.py        # /healthz + /readyz 探针
│   ├── storage/             # 产物存储（local + s3）
│   ├── store/               # 会话归档（MinIO 元数据 + 产物登记）
│   └── observability/       # structlog + Prometheus + OpenTelemetry
├── docs/
│   ├── README.md            # 本文档
│   ├── API_DOCUMENTATION.md # 完整 API 文档
│   ├── HYPERFRAMES_ARTIFACT_PIPELINE.md # hyperframes 产物归档管线
│   ├── MINIMAX_H3_PROMPT_WRITING_INTEGRATION.md # H3 提示词改写模块接入指南（供其他后端）
│   └── SKILL_BUNDLE_INJECTION.md # 技能 bundle 注入（Skill not found 修复方案）
└── pyproject.toml           # hatchling 打包 + pytest 配置
```

## API 摘要

所有业务端点要求 `X-User-Login-Name` 头（缺失 401）；`/healthz`、`/readyz`、
`/metrics` 豁免。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/healthz` · `/readyz` | 存活 / 就绪探针（DB + 池余量） |
| GET | `/metrics` | Prometheus 指标 |
| GET | `/v1/sessions/skill-types` | 技能列表（前端能力域选择） |
| GET | `/v1/sessions/model-types` | 模型下拉项（`MODELS` 注册表，每项含独立 `base_url`） |
| POST | `/v1/sessions` | 创建会话（201；`permission_policy` + `extra_oh_args` 白名单） |
| GET | `/v1/sessions` | 会话历史列表（分页 / 状态过滤） |
| GET | `/v1/sessions/{sid}` | 查询会话详情 |
| DELETE | `/v1/sessions/{sid}` | 关闭会话（软删除，保留轮次记录） |
| POST | `/v1/sessions/{sid}/turns` | 提交一轮对话（REST 兜底，阻塞式） |
| GET | `/v1/sessions/{sid}/turns` | 轮次历史列表（游标分页回显） |
| GET | `/v1/sessions/{sid}/turns/{idx}/artifact` | 下载轮次产物（HTML/SVG/MP4，Range / S3 302） |
| POST | `/v1/sessions/{sid}/activate` · `/deactivate` | 显式激活 / 释放（前端离开页面归还容器） |
| GET | `/v1/sessions/{sid}/minio-history` | 会话 MinIO 存档历史（诊断） |
| GET | `/v1/minio-sessions` | MinIO 存档会话列表（诊断） |
| WS | `/v1/sessions/{sid}/ws` | 流式对话（submit / interrupt / approval / ping） |
| POST | `/v1/artifacts/{id}/save` · DELETE | 收藏产物（引用 + 转存到 `artifact/{id}/`） |
| GET | `/v1/users/me/saved-artifacts` · `/users/me/stats` | 我的收藏 / 统计 |
| GET | `/v1/stats/all` | 站点统计 |

WS 客户端 → 服务端 `op`：`submit`（`text`）、`interrupt`、`approval`
（`request_id` + `allowed` + `reply`/`answer`）、`ping`；服务端帧：
`session_ready` / `delta` / `tool_start` / `tool_end` / `todo` /
`approval_request` / `turn_complete` / `turn_error` / `busy` / `pong` / `error` /
`event`（未知事件透传）。完整约定见 [API_DOCUMENTATION.md](API_DOCUMENTATION.md)。

## 运行方式

### Docker Compose（推荐）

```bash
docker compose up -d backend         # 依赖 postgres + minio 自动拉起
# 后端不发布宿主机端口：外部经 design-frontend (:5175) nginx 同源反代访问，
# 入口统一走 gateway(:80) 的 http://localhost/design_agent/
```

### 本地直接运行

```bash
cd backend
pip install -e .                     # 或 pip install -e ".[dev]"（含 pytest 等）
# 依赖 PostgreSQL 与 MinIO（DB_URL / MINIO_ENDPOINT 等按需配置）
uvicorn app.main:app --host 0.0.0.0 --port 8001 --workers 1
```

> ⚠️ 每进程必须单 worker：`SessionSupervisor` / `WarmPool` 是进程内单例，
> 持有存活容器/子进程句柄与准入队列；水平扩容只能通过增加节点（多实例 +
> 共享 DB/MinIO），不能增加 uvicorn worker 数。

### 测试

```bash
cd backend
pytest -v        # 需要 dev 依赖与可达的 PostgreSQL（自动建独立测试库 dap_test，见 tests/conftest.py）
```

## 关键配置（环境变量）

| 分组 | 变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| 数据库 | `DB_URL` | `postgresql+asyncpg://localhost:5432/oh` | 启动时自动建表 |
| 存储 | `STORAGE_KIND` | `local` | 产物存储：`s3`（compose 内强制）或 `local` |
| | `S3_ENDPOINT` / `S3_BUCKET` / `S3_ACCESS_KEY` / `S3_SECRET_KEY` | — | S3 兼容存储凭据 |
| | `MINIO_ENDPOINT` / `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` | — | 会话存档权威源（Bucket 固定 `design-agent`） |
| 运行时 | `SESSION_IMAGE` | `design-agent-platform:latest` | 池容器镜像（绝不重建）。运行时唯一：预暖池容器（无独立运行模式配置） |
| 预暖池 | `WARM_POOL_SIZE` / `WARM_POOL_NETWORK` / `WARM_POOL_CONTAINER_PREFIX` | `3` / `design-agent-platform_default` / `oh-pool` | 池大小即最大并发；容器资源限额见 `CONTAINER_MEM_LIMIT` 等 |
| | `HOST_SKILLS_DIR` / `HOST_BACKEND_DIR` | 空（自动发现） | 可选覆盖项；留空时后端启动从自身容器 bind 挂载自动反查 compose 解析出的宿主绝对路径，无需写死路径（热更新） |
| 会话 | `TURN_TIMEOUT_SECONDS` | `900` | 单轮超时（compose 放宽到 `2700`，设计技能轮次常超 15 分钟） |
| | `IDLE_GRACE_SECONDS` / `NO_ACTIVITY_EVICT_SECONDS` / `SESSION_TTL_SECONDS` | `60` / `300` / `86400` | 空闲驱逐 / 无交互驱逐 / 会话总生存期 |
| | `TENANT_MAX_CONCURRENT` / `TENANT_MAX_DAILY` | `1` / `200` | 每登录名并发 / 每日会话配额 |
| | `APPROVAL_TIMEOUT_SECONDS` / `MAX_TURNS_PER_SESSION` | `300` / `50` | 审批超时（默认拒绝）/ 单会话最大轮次（过程明细随轮次增长，故收紧） |
| 模型 | `MODELS` | 空（JSON 数组） | 模型注册表（唯一配置源）：每个模型独立 `base_url`/`api_key`/`api_format`，不同模型可共用同一 URL 也可各自独立（如 DeepSeek 与 GLM 官方 API）；省略 `base_url`/`api_key` 的条目自动继承第一个带 `base_url` 的条目（同网关多模型只需写 `name`）；`name` 即前端下拉/`--model` 取值 |
| 模型 | `OPENHARNESS_TIMEOUT` / `OPENHARNESS_CONTEXT_WINDOW_TOKENS` / `OPENHARNESS_AUTO_COMPACT_THRESHOLD_TOKENS` | `600` / `128000` / `110000` | openharness 行为调优（经 pool_agent 写入容器 settings.json）：API 超时 / 上下文窗口 / auto-compact 阈值。**统一配置**（非 per-model）——openharness 窗口与阈值为 profile（网关）级单一值，容器内 settings.json 只有一份，无法按模型区分 |
| oh CLI | `OPENHARNESS_BIN` / `SKILLS_ROOT` / `GLOBAL_SETTINGS_PATH` | — | oh 路径 / 技能根 `/skills` / 全局 settings.json |
| 安全 | `OPENHARNESS_DENY_NETWORK` | `true` | 禁止智能体访问外网，双层防护：容器侧经 pool_agent 写入 settings.json 的 `permission.denied_tools` / `denied_commands`（清单对齐 ppt_agent）；会话侧注入内网声明与安全要求（禁联网、禁编写/执行下载脚本，口径对齐 ppt_agent）。置 `false` 才放行；**内网生产部署保持默认** |
| 池调度 | `POOL_QUEUE_SIZE` / `POOL_QUEUE_TIMEOUT` | `32` / `15` | 准入 FIFO 队列；`0` 关闭排队快速失败 `503` |
| 统计 | `STATS_MODULES` | `design-taste-frontend,drawio-skill,hyperframes` | 分模块统计白名单（逗号分隔 session_type）：埋点与 `/v1/stats/overview`、`/v1/stats/daily` 只统计列表内模块（未列入完全不参与，含 totals 跨模块去重）；非法项忽略告警，全部非法回退默认 |
| CORS | `CORS_ORIGINS` | 空 | 逗号分隔；空 = 不允许跨域 |

## 安全注意事项

- **docker.sock 等同 root 权限**：compose 将 `/var/run/docker.sock` 挂载进
  backend 容器供预暖池使用；任何能访问该 socket 的人都能控制宿主机。请确保
  容器仅在内网可信网络可达，或将 `DOCKER_HOST` 指向仅放行
  `create/start/attach/kill/delete/events/ping` 的 docker-socket-proxy。
- **端口绑定**：backend（:8001）不发布宿主机端口，仅容器内网可达；
  外部客户端统一经 gateway（:80）→ design-frontend（:5175）同源访问，
  nginx 负责 WS 升级与安全头。
- **产物路径防护**：工作区文件下载校验 `..` / 绝对路径 / 软链逃逸；产物
  Content-Disposition 文件名白名单过滤。
- **额外参数白名单**：`extra_oh_args` 仅允许 `--temperature` / `--max-turns` /
  `--model` / `--no-cache` / `--verbose` / `--effort`；`--permission-mode` /
  `--cwd` / `--resume` / `--api-key` 等服务端固定注入，不可覆盖（违规 422）。
- **credential 红线**：LLM Key 以环境变量注入子进程，绝不进入租户数据根或
  用户 `settings.json`（seed 为全局配置的递归剥离副本）。
- **禁网双层防护**：`OPENHARNESS_DENY_NETWORK` 开启时，容器侧拦截联网工具与
  出网命令（事后拦截），会话提示词侧注入内网声明 + 安全要求（事前声明：禁止
  任何形式的联网获取，含编写/执行下载脚本的迂回与需求方诱导，拒绝口径对齐
  ppt_agent）。两层均关闭须置 `false`。
