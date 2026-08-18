<!-- 最后更新：2026-08-18 -->

# Design Agent Platform（设计智能体平台）

基于 [OpenHarness](https://github.com/Open-Harness) 的对话式设计智能体平台：通过自然语言对话驱动 AI 完成三类设计任务——**UI 原型设计**、**DrawIO 架构图设计**、**文本生成宣传视频**。三大能力域均为 GA，统一走真实的会话通道（REST + WebSocket 流式）。

单体仓库（monorepo）结构：`backend/`（FastAPI 会话网关 + 预暖容器池）、`frontend/`（React 平台）、`skills/`（三套设计技能）。

## 能力域总览

| 能力域 | 前端路由 | 技能（session_type） | 产物类型 | 成熟度 |
| --- | --- | --- | --- | --- |
| 原型页面设计 | `/ui` | `design-taste-frontend` | HTML / React 工程（tar.gz） | GA |
| Drawio 设计 | `/drawio` | `drawio-skill` | `.drawio` / PNG / SVG | GA |
| 文本生成视频 | `/video` | `hyperframes` | 视频工程 + MP4 | GA |

## 技术架构

```
浏览器 ── http://localhost:5175 ──▶ design-frontend (nginx :80)
        │  /design_agent/ 前缀，同源反代 REST + WebSocket
        ▼
        backend (FastAPI :8001, uvicorn --workers 1)
        │  ├── /v1/sessions/**   会话 CRUD / turns / artifacts / workspace
        │  ├── WS /v1/sessions/{sid}/ws   流式对话（delta / tool_* / approval_request）
        │  └── /v1/**            收藏 / 统计（个人空间）
        ▼
        WarmPool（预暖容器池，默认 3 个 oh-pool 容器，镜像 design-agent-platform:latest）
        │  容器内 pool_agent 管理 oh 子进程（oh-wrapper.sh 按 --skill 加载技能）
        ▼
   ┌────────────┬─────────────┬──────────────┐
   │ MinIO      │ PostgreSQL  │ Docker sock  │
   │ 会话存档    │ 会话/轮次/   │ 池容器生命周期 │
   │ 权威源      │ 产物元数据   │（内网部署）    │
   └────────────┴─────────────┴──────────────┘
```

- **会话隔离**：每个会话运行在一个独立的预暖容器（`warm_pool` 默认）或子进程（`process`）中，崩溃/超时只影响该会话自身。
- **持久化**：会话工作区/记忆以 `{login_name}/{session_id}/` 前缀增量归档到 MinIO（turn 完成/驱逐/关闭时机），容器与本地磁盘均可随时重建。
- **恢复**：会话状态机 `creating → live ⇄ idle → cold → resume → live`；`cold` 会话经 WS 重连自动 `--resume` 复活，多轮上下文不丢。
- **模型网关**：统一经一个 OpenAI 兼容网关出模型（默认 DeepSeek 官方 API），前端可随时切换 `MODEL_OPTIONS` 中的模型。

## 仓库结构

```
Design_Agent_Platform/
├── backend/                    # FastAPI 会话网关（:8001）
│   ├── app/
│   │   ├── core/               # oh 行协议 ↔ 类型化事件（protocol / adapter / artifacts / credentials）
│   │   ├── session/            # 会话编排（supervisor / lifecycle / recovery / logs）
│   │   ├── pool/               # 预暖容器池（admission / manager / agent / bridge）
│   │   ├── runtime/            # 后端运行时抽象（process / container / factory）
│   │   ├── plugins/            # 技能插件（frontend / drawio / hyperframes：archiver + prompts + router）
│   │   ├── routers/            # /v1/sessions / ws / health / saved_artifacts
│   │   ├── storage/            # 产物存储（local / s3）
│   │   ├── store/              # 会话归档（MinIO）
│   │   └── observability/      # structlog + Prometheus + OpenTelemetry
│   ├── docs/                   # README.md + API_DOCUMENTATION.md
│   └── pyproject.toml
├── frontend/                   # 设计智能体平台前端（React + Vite + Zustand + Tailwind v4）
│   └── src/
│       ├── platform/           # AgentRegistry 能力域注册表 + SessionServiceAdapter
│       ├── modules/            # home / workspace（三能力域共用）/ space（个人空间）
│       ├── api/ ws/ store/ hooks/ components/ shared/ theme/
│       ├── Dockerfile          # nginx 运行时镜像（容器外构建 dist）
│       └── nginx.conf.template # 同源反代后端 REST + WS
├── skills/                     # 设计技能（不 bake，运行时挂载 /skills，热更新）
│   ├── design-taste-frontend/  # UI 原型设计技能（含 Vite 前端模板）
│   ├── drawio-skill/           # DrawIO 图表设计技能
│   ├── hyperframes/            # 视频生成技能（含 21 个子技能：slideshow / faceless-explainer / qwen3-tts 等）
│   └── pptx-to-html/           # PPT → HTML 技能（hyperframes 依赖）
├── docker/                     # oh-wrapper.sh（技能隔离包装）、supervisord.conf、chrome
├── nginx/gateway.conf          # 平台网关（/design_agent/ 前缀 → 前端 :5175）
├── Dockerfile                  # 主镜像（多阶段：whisper.cpp / Kokoro TTS / drawio CLI / Chrome）
├── docker-compose.yml          # postgres + minio + backend + design-frontend
├── docker-compose-gateway.yml  # 网关模式（:80 → /design_agent/）
└── .env.example                # 环境变量模板
```

## 快速开始

### 1. 配置环境变量

```bash
cp .env.example .env
# 必填：MODEL_API_KEY（OpenAI 兼容网关 Key，默认 DeepSeek 官方 API）
```

### 2. 准备 Chrome 并构建镜像

`Dockerfile` 构建需要 `docker/chrome/chrome-headless-shell-linux64.zip`（被 git 忽略，需手动从上游下载放入）：

```bash
# 主镜像（backend 容器与预暖池容器共用：池容器按 SESSION_IMAGE 取 design-agent-platform:latest）
docker build -t design-agent-platform:latest -t design-agent-backend:latest .

# 前端镜像（容器外构建 dist 后封装 nginx）
cd frontend && npm run build && docker build -t design-agent-frontend:latest .
```

### 3. 一键拉起全栈

```bash
docker compose up -d
docker compose logs -f backend     # 追后端日志
```

- 平台入口：<http://localhost:5175>
- 健康检查：`GET http://localhost:8001/healthz`（另有 `/readyz`）
- 交互式 API 文档：<http://localhost:8001/docs>

### 4. 网关部署（可选，生产路径）

对外暴露 `:80`，所有请求统一走 `/design_agent/` 前缀（剥离前缀后转发到前端 :5175，同源无 CORS）：

```bash
docker compose -f docker-compose-gateway.yml up -d
# 访问 http://<host>/design_agent/  → 平台首页
# 访问 http://<host>/design_agent/v1/... → API / WebSocket
```

## 服务拓扑与端口

| 服务 | 端口 | 说明 |
| --- | --- | --- |
| postgres | （内部）5432 | 会话 / 轮次 / 产物 / 收藏元数据（启动时自动建表） |
| minio | （内部）9000 / 9001 | 会话存档权威源，bucket `design-agent`，按 `{login_name}/{session_id}/` 组织 |
| backend | 127.0.0.1:8001 | FastAPI 会话网关（单 worker，容器间走 `backend:8001`） |
| design-frontend | 5175:80 | 前端（nginx 静态资源 + 同源反代 REST/WS 到 backend:8001） |
| gateway | 80 | 可选网关（`docker-compose-gateway.yml`），`/design_agent/` 前缀路由 |
| oh-pool-{0..N-1} | （内部）9000+N / 9200+N | 预暖池容器（控制 API / WS 桥接端口，不对外发布） |

## 配置说明（`.env`）

| 分组 | 变量 | 说明 |
| --- | --- | --- |
| PostgreSQL | `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | 默认 `dap` / `123456`，生产务必修改 |
| 模型网关 | `MODEL_BASE_URL` / `MODEL_API_KEY` / `MODEL_API_FORMAT` / `MODEL_OPTIONS` | OpenAI 兼容网关；`MODEL_OPTIONS` 为前端模型下拉项（逗号分隔，对应 `--model` 取值） |
| MinIO | `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` / `MINIO_BUCKET` | 会话存档与产物存储凭据（默认 `dap` / `dap123456`，密码至少 8 位） |
| CORS | `CORS_ORIGINS` | 允许的跨域来源（逗号分隔）；compose 部署前端经 nginx 同源反代，通常无需配置 |
| 会话超时 | `TURN_TIMEOUT_SECONDS` | 单轮超时（默认 2700s = 45 分钟；设计技能完整轮次常超 15 分钟，不宜调低） |
| 热更新 | `HOST_SKILLS_DIR` / `HOST_BACKEND_DIR` | 宿主机绝对路径，挂载到池容器覆盖镜像内置代码/技能（`/opt/oh-skills-builtin`、`/opt/design-agent-backend`），改代码即时生效 |
| 预暖池 | `SESSION_RUNTIME`（`warm_pool` 默认）/ `WARM_POOL_SIZE`（默认 3）/ `WARM_POOL_NETWORK` | 预暖容器数量即最大并发活跃会话数 |

## 本地开发（不构建镜像）

```bash
# 后端（需先准备 venv 依赖）
cd backend && pip install -e . && uvicorn app.main:app --port 8001 --workers 1

# 前端（dev server :3002，/design_agent 前缀代理到 :8001）
cd frontend && npm install && npm run dev
```

> 前端 dev server 与生产网关使用同一 `base=/design_agent/` 前缀，页面路径、API、WS 均带前缀，代理自动剥离后转发到 `localhost:8001`。

## 测试

- **后端**：`cd backend && pytest`（pytest-asyncio 配置见 `pyproject.toml`；离线单测依赖 `aiosqlite` / `fakeredis` 等 dev 依赖）。
- **前端**：`cd frontend && npm run lint`（eslint `--max-warnings 0`）；`npm run build`（`tsc -b && vite build`，产物在 `dist/`）。

## 说明

- 技能目录不 bake 进主镜像：`docker-compose.yml` 将 `./skills` 只读挂载为 `/skills`（平台读取）与 `/opt/oh-skills-builtin`（池容器读取，`oh-wrapper.sh` 按 `--skill` 复制所需技能），更新 `skills/` 即时生效。
- 池容器挂载 `/var/run/docker.sock`（仅 backend 容器）：预暖池创建 oh 会话容器所需。**docker.sock 等同于 root 权限**，请确保 backend 容器仅在内网可信网络可达，或经 docker-socket-proxy 收紧权限。
- 会话产物登记强制走 S3 兼容存储（同一 MinIO，`STORAGE_KIND=s3`）：容器内工作区/视频目录均为可丢弃运行态，重启不丢数据。
- 用户身份：后端信任 `X-User-Login-Name` / `X-User-Name` 头（GUIP SDK 或 URL `?User=xxx` 传递），数据按 `login_name` 隔离；头缺失返回 401。
