<!-- 最后更新：2026-09-28 -->

# Design Agent Platform（设计智能体平台）

基于 [OpenHarness](https://github.com/Open-Harness) 的对话式设计智能体平台：通过自然语言对话驱动 AI 完成三类设计任务——**UI 原型设计**、**DrawIO 架构图设计**、**文本生成宣传视频**。三大能力域均为 GA，统一走真实的会话通道（REST + WebSocket 流式）。

单体仓库（monorepo）结构：`backend/`（FastAPI 会话网关 + 预暖容器池）、`frontend/`（React 平台）、`skills/`（三套设计技能）。

## 能力域总览

| 能力域 | 前端路由 | 技能（session_type） | 产物类型 | 成熟度 |
| --- | --- | --- | --- | --- |
| 网页原型界面生成助手 | `/ui` | `design-taste-frontend` | HTML / React 工程（tar.gz） | GA |
| Drawio 设计 | `/drawio` | `drawio-skill` | `.drawio` / PNG / SVG | GA |
| 文本生成视频 | `/video` | `hyperframes` | 视频工程 + MP4 | GA |

## 技术架构

```
浏览器 ── http://localhost:5175 ──▶ design-frontend (nginx :80)        ┐ 两个入口、
       └ http://localhost:5176 ──▶ design-ui-frontend (nginx :80)     ┘ 同一个后端
        │  /design_agent/ 或 /design_ui/ 前缀，同源反代 REST + WebSocket
        ▼
        backend (FastAPI :8001, uvicorn --workers 1)
        │  ├── /v1/sessions/**   会话 CRUD / turns / artifacts / workspace
        │  ├── WS /v1/sessions/{sid}/ws   流式对话（delta / tool_* / approval_request）
        │  └── /v1/**            收藏 / 统计（个人空间、分模块使用统计）
        ▼
        WarmPool（预暖容器池，默认 3 个 oh-pool 容器，镜像 design-agent-platform:latest）
        │  容器内 pool_agent 管理 oh 子进程（backend 按 session_type 打包注入技能）
        ▼
   ┌────────────┬─────────────┬──────────────┐
   │ MinIO      │ PostgreSQL  │ Docker sock  │
   │ 会话存档    │ 会话/轮次/   │ 池容器生命周期 │
   │ 权威源      │ 产物元数据   │（内网部署）    │
   └────────────┴─────────────┴──────────────┘
```

- **会话隔离**：每个会话运行在一个独立的预暖容器（`warm_pool` 默认）或子进程（`process`）中，崩溃/超时只影响该会话自身。
- **持久化**：会话工作区/记忆以 `{login_name}/{module}/{session_id}/` 前缀增量归档到 MinIO（`module` 为技能模块，模块隔离；归档时机为 turn 完成/驱逐/关闭），容器与本地磁盘均可随时重建。
- **模块隔离**：各能力域按 `SkillConfig.workspace_base_name` 划分独立模块（`design-workspace` / `drawio-workspace` / `video-workspace`），工作区目录（`{WORKSPACE_ROOT}/{module}/{sid}`）与 MinIO 存档 key（`{login_name}/{module}/{sid}/`）均按模块分层，互不串扰。
- **产物轮次保留**：每技能按 `retain_artifact_turns` 保留最近 N 轮产物（页面设计 / 流程图保留 10 轮，视频渲染产物体积大仅保留当前轮 + 上一轮，即 2 轮）；超出部分在轮次完成时自动裁剪（TurnArtifact 元数据行 + 对应存储对象），前端轮次切换条同步收敛。
- **恢复**：会话状态机 `creating → live ⇄ idle → cold → resume → live`；`cold` 会话经 WS 重连自动 `--resume` 复活，多轮上下文不丢。
- **模型网关**：统一经 OpenAI 兼容网关出模型（默认 DeepSeek 官方 API）。模型由 `MODELS` 注册表配置（JSON 数组）：`name` 支持逗号分隔多个模型名（同网关多模型写一个条目，自动展开并进入 oh 的 `allowed_models`），也可逐条配置独立 URL/Key 指向不同提供商，前端可随时切换。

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
│   └── hyperframes/            # 视频生成技能（含 21 个子技能：slideshow / faceless-explainer / qwen3-tts 等）
├── docker/                     # chrome（构建辅助资源）
├── nginx/gateway.conf          # 平台网关（/design_agent/ → :5175、/design_ui/ → :5176）
├── Dockerfile                  # 主镜像（多阶段：whisper.cpp / Kokoro TTS / drawio CLI / Chrome）
├── docker-compose.yml          # postgres + minio + backend + design-frontend
├── docker-compose-gateway.yml  # 网关模式（:8848 → /design_agent/ 与 /design_ui/）
├── design-ui-frontend/         # UI 独立前端（独立源码 + Dockerfile + 镜像 + compose）
└── .env.example                # 环境变量模板
```

## 快速开始

### 1. 配置环境变量

```bash
cp .env.example .env
# 必填：MODELS（模型注册表 JSON 数组，含 base_url / api_key，默认 DeepSeek 官方 API）
```

### 2. 准备 Chrome 并构建镜像

`Dockerfile` 构建需要 `docker/chrome/chrome-headless-shell-linux64.zip`（被 git 忽略，需手动从上游下载放入）：

```bash
# 主镜像（backend 容器与预暖池容器共用：池容器按 SESSION_IMAGE 取 design-agent-platform:latest）
docker build -t design-agent-platform:latest -t design-agent-backend:latest .

# 前端镜像（容器外构建 dist 后封装 nginx）
cd frontend && npm run build && docker build -t design-agent-frontend:latest .
```

> UI 独立前端**不在本工程构建** —— 它已拆分为仓库根的独立工程
> [`design-ui-frontend/`](design-ui-frontend/README.md)（自己的源码、Dockerfile、
> 镜像与 compose），详见「快速开始 · 5. UI 服务独立入口」。

### 3. 一键拉起全栈

```bash
docker compose up -d
docker compose logs -f backend     # 追后端日志
```

- 平台入口：<http://localhost:5175>（或经网关 <http://localhost:8848/design_agent/>）
- UI 服务入口：<http://localhost:8848/design_ui/>（可选，由独立工程 `design-ui-frontend/` 提供，见下节 5）
- 健康检查：`GET http://localhost:5175/healthz`（design-frontend 同源反代到 backend）
- 交互式 API 文档：backend 端口未发布到宿主机，需 `docker exec` 进容器或临时加 `-p` 映射访问

### 4. 网关部署（可选，生产路径）

对外暴露 `:8848`，请求统一带入口前缀（`/design_agent/` 或 `/design_ui/`；剥离前缀后转发到对应前端，同源无 CORS）：

```bash
docker compose -f docker-compose-gateway.yml up -d
# 访问 http://<host>:8848/design_agent/  → 平台首页
# 访问 http://<host>:8848/design_agent/v1/... → API / WebSocket
```

### 5. UI 服务独立入口（可选）

把 UI 原型能力域作为**独立服务入口**对外提供：`/design_ui/` 与主栈 `/design_agent/`
并存。前端已拆分为仓库根的独立工程 [`design-ui-frontend/`](design-ui-frontend/README.md)
—— 独立源码、独立 Dockerfile、独立镜像、独立 compose，**不新增后端、不新增任何预暖容器**。

```bash
cd design-ui-frontend
npm ci && npm run build                             # ① 构建产物（前缀固定在 vite.config.ts 的 BASE）
docker build -t design-agent-ui-frontend:latest .   # ② 构建独立镜像
docker compose up -d                                # ③ 起 UI 前端（加入主栈网络）
# ④ 网关已含 /design_ui/ location（nginx/gateway.conf），重启网关使其生效：
docker compose -f ../docker-compose-gateway.yml up -d --force-recreate gateway

# 访问 http://<host>:8848/design_ui/  → UI 服务首页
```

- **共享**：后端、会话库 / 统计 / 收藏 / 容器池，全部与主栈同一份；并发额度也是同一个
  `WARM_POOL_SIZE`（两个入口抢同一批容器，不是各自一份）。
- **隔离**：独立镜像 `design-agent-ui-frontend:latest`、容器名 `design-ui-frontend`、
  宿主端口 `5176`、compose 项目名 `design-ui-frontend`，可独立重启/回滚
  （`cd design-ui-frontend && docker compose down`）。
- **源码已分叉**：`design-ui-frontend/` 与 `frontend/` 自 2026-09-23 拆分后各自演进，
  不再自动同步；改一处不会影响另一处。
- 完整的机制说明、容量账与备选方案见 [`docs/SPLIT_DEPLOYMENT_PLAN_2026-09-22.md`](docs/SPLIT_DEPLOYMENT_PLAN_2026-09-22.md)。

## 服务拓扑与端口

| 服务 | 端口 | 说明 |
| --- | --- | --- |
| postgres | （内部）5432 | 会话 / 轮次 / 产物 / 收藏元数据（启动时自动建表） |
| minio | （内部）9000 / 9001 | 会话存档权威源，bucket `design-agent`，按 `{login_name}/{module}/{session_id}/` 组织（`module` 为技能模块，模块隔离） |
| backend | （内部）8001 | FastAPI 会话网关（单 worker；不发布宿主机端口，仅容器内网 `backend:8001`） |
| design-frontend | 5175:80 | 主栈前端（nginx 静态资源 + 同源反代 REST/WS 到 backend:8001） |
| design-ui-frontend | 5176:80 | UI 独立前端（`design-ui-frontend/`，独立镜像 `design-agent-ui-frontend:latest`，产物按 `/design_ui/` 构建；后端与容器池复用主栈） |
| gateway | 8848 | 可选网关（`docker-compose-gateway.yml`），`/design_agent/` 与 `/design_ui/` 前缀路由 |
| oh-pool-{0..N-1} | （内部）9000+N / 9200+N | 预暖池容器（控制 API / WS 桥接端口，不对外发布） |

## 配置说明（`.env`）

| 分组 | 变量 | 说明 |
| --- | --- | --- |
| PostgreSQL | `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | 默认 `dap` / `123456`，生产务必修改 |
| 模型网关 | `MODELS` | 模型注册表（JSON 数组，唯一配置源）：`name` 即前端模型下拉项（对应 `--model` 取值），支持逗号分隔多个模型名（同网关多模型写一个条目，自动展开并自动进入 oh 的 `allowed_models`）；每模型可独立 `base_url`/`api_key`/`api_format` 指向不同提供商，省略则继承第一个带 `base_url` 的条目（默认网关） |
| MinIO | `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` / `MINIO_BUCKET` | 会话存档与产物存储凭据（默认 `dap` / `dap123456`，密码至少 8 位） |
| CORS | `CORS_ORIGINS` | 允许的跨域来源（逗号分隔）；compose 部署前端经 nginx 同源反代，通常无需配置 |
| 管理员 | `ADMIN_LOGIN_NAMES` | 可读全站统计 `GET /v1/stats/all` 的登录名白名单（逗号分隔）；**留空表示无人可读** |
| 统计白名单 | `STATS_MODULES` | 参与分模块统计的 `session_type`（逗号分隔，默认 `design-taste-frontend,drawio-skill,hyperframes`）：埋点入口与 `/v1/stats/overview`、`/v1/stats/daily` 只统计列表内模块，未列入的模块完全不参与（含 `totals`）；非法项忽略并告警，全部非法回退默认三模块 |
| 会话超时 | `TURN_TIMEOUT_SECONDS` | 单轮超时（默认 2700s = 45 分钟；设计技能完整轮次常超 15 分钟，不宜调低） |
| 热更新 | `HOST_SKILLS_DIR` / `HOST_BACKEND_DIR` | 可选（留空即可）：后端启动自动从自身容器挂载反查 compose 解析出的宿主绝对路径，挂载到池容器覆盖镜像内置代码/技能（`/skills`、`/opt/design-agent-backend`），改代码即时生效；仅当 compose 布局特殊时才需显式指定路径 |
| 预暖池 | `WARM_POOL_SIZE`（默认 3）/ `WARM_POOL_NETWORK` | 预暖容器数量即最大并发活跃会话数 |

## 本地开发（不构建镜像）

```bash
# 后端（需先准备 venv 依赖，独立运行时可自由监听端口）
cd backend && pip install -e . && uvicorn app.main:app --port 8001 --workers 1

# 前端：已取消 dev proxy（backend 端口不发布宿主机，dev server 无法直连后端）；
# 改代码 → npm run build → 产物挂载进 design-frontend 验证（容器外构建模式）
cd frontend && npm install && npm run build
```

> 联调统一走生产链路：`docker compose up -d` 后访问 `http://localhost:5175`
> （或经网关 `http://localhost:8848/design_agent/`）。前端 dev server 与生产网关
> 使用同一 `base=/design_agent/` 前缀；如需 `npm run dev` 直连后端，请临时给
> backend 加 `-p` 映射，勿在 compose 中长驻。

## 分模块使用统计（埋点与查询）

平台提供分模块使用统计，**参与统计的模块由 `STATS_MODULES` 白名单配置**（逗号分隔的 `session_type`，默认三设计模块 `design-taste-frontend` / `drawio-skill` / `hyperframes`）。未列入白名单的模块**完全不参与统计**：埋点入口拒绝（422）、模块明细不出现、`totals` 跨模块去重也不受其影响。统计口径：

| 指标 | 口径 | 数据源 |
| --- | --- | --- |
| 访问数 `access_count` | 每次进入模块 +1，累计（不按用户去重） | `module_access_daily`（按日聚合，前端埋点写入） |
| 会话数 `session_count` | 累计创建的 Session 数；**软删除不扣除**（不过滤 `deleted`） | `conversations` |
| 对话轮数 `turn_count` | 累计产生的对话轮数；**软删除不扣除** | `conversations.turn_count` 求和 |
| 活跃量 `active_user_count` | 进入过模块的**去重用户数**（点击侧）；最小粒度（日 × 模块）内按人去重，**向上可加**（人次口径） | `module_access_daily` 聚合列；累计值来自 `module_access_user_mark` |
| 实际量 `actual_user_count` | 产生过会话的**去重用户数**（会话侧）；跨模块/跨天**均去重、不可加** | `conversations.login_name` |

> 两个用户指标**互不求并集**：点击侧只存每日数字、无身份信息，无法与
> 会话侧求并集；且当天建会话的人几乎必然先进过模块页，两者高度重叠。
> 纯浏览者（只进入未建会话）计入 `active_user_count`，不计入 `actual_user_count`。

### 读取：`GET /v1/stats/overview`

curl 调用（沿用统一身份头 `X-User-Login-Name`，缺失返回 401；入口区分部署——直连前端走无前缀 `http://localhost:5175/v1/stats/overview`，网关模式走 `http://localhost:8848/design_agent/v1/stats/overview`）：

```bash
curl -s -H "X-User-Login-Name: <login>" http://localhost:8848/design_agent/v1/stats/overview
```

响应固定返回三个模块 + 合计 `totals`（0 值也返回）：

```json
{
  "modules": [
    {"key": "ui",     "session_type": "design-taste-frontend", "access_count": 12, "session_count": 5, "turn_count": 30, "artifact_count": 26, "active_user_count": 8, "actual_user_count": 5},
    {"key": "drawio", "session_type": "drawio-skill",          "access_count": 8,  "session_count": 3, "turn_count": 17, "artifact_count": 15, "active_user_count": 5, "actual_user_count": 3},
    {"key": "video",  "session_type": "hyperframes",           "access_count": 4,  "session_count": 2, "turn_count": 9,  "artifact_count": 2,  "active_user_count": 4, "actual_user_count": 2}
  ],
  "totals": {"access_count": 24, "session_count": 10, "turn_count": 56, "artifact_count": 43, "active_user_count": 12, "actual_user_count": 8}
}
```

> 累计口径下 `totals.active_user_count` / `totals.actual_user_count` 均为**跨模块整体去重**值，
> 不等于三模块之和（同一用户可能使用多个模块）。
>
> 注意 `active_user_count` 在 `/daily` 里是**人次口径**（按日按模块累加），与本接口的去重人数
> 数值不同 —— 详见「按日读取」章节的对照表。

### 埋点：`POST /v1/stats/module-access`

前端在用户进入模块（`ModuleWorkspacePage` 挂载）时自动上报一次；`session_type` 仅接受 `STATS_MODULES` 白名单内的值（默认 `design-taste-frontend` / `drawio-skill` / `hyperframes` 三个），非法或未列入白名单的值返回 422：

```bash
curl -s -X POST -H "X-User-Login-Name: <login>" -H "Content-Type: application/json" \
  -d '{"session_type":"design-taste-frontend"}' \
  http://localhost:8848/design_agent/v1/stats/module-access
```

- 前端埋点实现：`frontend/src/modules/workspace/ModuleWorkspacePage.tsx` 挂载时 fire-and-forget 上报（失败静默，不阻塞导航），经统一客户端 `frontend/src/api/stats.ts`（`API_BASE_PATH=/design_agent`，自动注入身份头）。
- 埋点**不保存逐次点击记录**：每次进入只把 `module_access_daily` 当天那一行
  `access_count` +1，并在该用户当天首次进入时 `active_user_count` +1（去重判定
  靠 `module_access_user_mark.last_counted_day`，一行一个用户，恒定不增长）。
- **写入原子、并发安全**：条件 `UPDATE ... WHERE last_counted_day < 今日` 与
  `INSERT ... ON CONFLICT DO NOTHING`、计数 `access_count = access_count + 1`
  均为单行原子语句，**无"读-改-写"**，并发上报既不漏计也不重复计数。
- **建表方式**：两张统计表与其余模型一并注册在 `backend/app/db/models.py` 的 `Base.metadata`，
  由 `backend/app/db/init.py::init_db()` 在启动时用 `create_all` 幂等创建（项目无 Alembic，
  **无需手写建表 DDL**）。
- **实现位置**：写入侧 `backend/app/stats/recorder.py`（`record_access()`，原子累加）；
  读取侧 `backend/app/stats/aggregator.py`（`aggregate_window()`，窗口取数 + Python 分桶）；
  路由 `backend/app/routers/stats.py`；表模型 `backend/app/db/models.py`。
- `access_count` / `active_user_count` 自埋点上线起累计，无历史数据；`session_count` / `turn_count` 自 `conversations` 即时可查（含历史数据）。

### 按日读取：`GET /v1/stats/daily?days=n`

查询最近 n 日，**响应先给区间总数、再给逐日详情**（`daily` **按日期降序**，最近的一天在前）：

```bash
curl -s -H "X-User-Login-Name: <login>" \
  "http://localhost:8848/design_agent/v1/stats/daily?days=7"
```

```json
{
  "range": {"days": 7, "start_date": "2026-08-26", "end_date": "2026-09-01"},
  "totals": {
    "access_count": 100, "session_count": 40, "turn_count": 250, "artifact_count": 180,
    "active_user_count": 80, "actual_user_count": 12,
    "by_module": [
      {"key": "ui", "session_type": "design-taste-frontend", "access_count": 50, "session_count": 20, "turn_count": 130, "artifact_count": 120, "active_user_count": 40, "actual_user_count": 8}
    ]
  },
  "daily": [
    {
      "date": "2026-09-01",
      "totals": {"access_count": 10, "session_count": 4, "turn_count": 25, "artifact_count": 18, "active_user_count": 8, "actual_user_count": 3},
      "by_module": [
        {"key": "ui", "session_type": "design-taste-frontend", "access_count": 5, "session_count": 2, "turn_count": 12, "artifact_count": 9, "active_user_count": 4, "actual_user_count": 2}
      ],
      "by_user": [
        {"login_name": "alice", "user_name": "张三", "session_count": 2, "turn_count": 12, "artifact_count": 9,
         "by_module": [
           {"key": "ui", "session_type": "design-taste-frontend", "session_count": 2, "turn_count": 12, "artifact_count": 9}
         ]}
      ]
    },
    {
      "date": "2026-08-31",
      "totals": {"access_count": 9, "session_count": 3, "turn_count": 20, "artifact_count": 15, "active_user_count": 7, "actual_user_count": 2},
      "by_module": [],
      "by_user": []
    }
  ]
}
```

- `days` 默认 7、上限 1000（超过按 1000 处理，不报错）；`daily` 恰好含 n 天、**按日期降序**（最近在前），无数据的日期各项为 0、`by_user` 为空数组。
- **`by_user`（逐用户下钻）**：每个日期内部再按用户拆分，给该用户当天的 `session_count` / `turn_count` / `artifact_count`（跨模块汇总 + `by_module` 分模块）。⚠️ **只含会话侧三项** —— 访问数 `access_count` / 活跃量 `active_user_count` 是按「日 × 模块」聚合的点击侧数字、**不落 `login_name`**（见「埋点」小节），无法归到具体用户，故不出现在 `by_user`。空 `login_name` 计入模块总量但不进 `by_user`。用户按活动量（轮次/会话/成果）倒序。
- **历史可回溯性（含新加指标）**：`session_count` / `turn_count` / `artifact_count` 均在**查询时实时**从 `conversations` / `conversation_turns` 原始表聚合，**无快照表**；因此**后加的指标也能立即统计到历史数据**，无需回填 —— 只要原始行还在即可。反之，`access_count` / `active_user_count` 只在埋点写入时增量累计、不回溯，埋点上线前无数据。`artifact_count` 尤其如此：它读的是轮次一直就在写的 `conversation_turns.artifacts` 列（早于该指标存在），加指标后即可统计此前生成的产物（软删除 / 会话终结会整体清空 `artifacts`、此类轮次不计）。
- **`artifact_count`（成果数）**：`conversation_turns.artifacts` 有值的轮次行数（一轮恰好一个产物，按 `started_at` 归日）。**三模块均按每轮计数**：产物裁剪（视频 retain=1）只删存储对象并把 `storage_key` 置 None，其余元数据保留（"该轮曾生成产物"可考，artifacts 仍非空）；轮次历史 / 下载按 `storage_key` 判定现役产物，前端仍只展示最新一轮。软删除 / 会话终结整体清空 artifacts，该会话不再计入（成果已删的自然语义）。⚠️ Python `None` 在 JSON 列落库为 JSON `null`（非 SQL NULL），统计用 `json_typeof(artifacts) != 'null'` 统一排除两种 null。
- **实时聚合，无快照表**：每次请求直接从 `module_access_daily` / `module_access_user_mark` / `conversations` / `conversation_turns` 聚合 —— **没有刷新端点、没有定时任务**，数据永远与原始表一致（新增数据无需任何操作即刻可见）。
- **查询量与天数无关**：窗口内一次性取数（访问 / 会话 / 轮次各 1 条查询）后在应用侧按「日期 × 模块」分桶，而非一天一天查。访问侧按 `day` 主键范围扫描，代价与点击次数无关。
- 归日时区固定 `Asia/Shanghai`；窗口边界与时间戳折算都在 **Python 侧**完成，不使用数据库特有日期函数（生产与单测均为 PostgreSQL，语义一致）。
- 按日统计依赖两个时间范围索引 `conversations(created_at)`、`conversation_turns(started_at)`，
  由 `backend/app/db/init.py::init_db()` 以 `CREATE INDEX IF NOT EXISTS` 显式创建 —— `create_all`
  **只建缺失的表、不会给已存在的表补索引**，故"表在、代码后来才加索引"的原地升级路径必须显式补。
  访问侧按 `module_access_daily` 的 `day` 主键范围扫描，无需额外索引。
- ⚠️ **两个用户指标的可加性不同**：`active_user_count`（活跃量）**可加**，区间为逐日之和（人次口径）；`actual_user_count`（实际量）**不可加**，区间在整个窗口内跨天去重（同一用户 3 天都实际使用 → 每天各 1，区间仍为 1）。
- ⚠️ **`/overview` 与 `/daily` 的 `active_user_count` 常常不相等 —— 这是正常的**：活跃量只在
  「日 × 模块」粒度内按人去重，**向上按人次累加**，因此两个接口是不同口径：

  | 接口 | `active_user_count` 含义 |
  | --- | --- |
  | `/daily` 的平台日值 | 三模块之和（**人次**）；区间值 = 逐日之和 |
  | `/overview` 的 `totals` | 跨模块**整体去重**人数 |

  > 实例：用户 A 当天用了 UI 和视频两个模块、用户 B 用了 drawio。
  > 三模块 `active_user_count` 各为 1 → `/daily` 当天平台值 = **3**（人次）；
  > 而 `/overview` 的 `totals.active_user_count` = **2**（A、B 两个人）。
  >
  > ⇒ **看人数（去重）用 `/overview`，看日活人次/趋势用 `/daily`**，不要拿两者直接比对。
- ⚠️ **按日 `turn_count` 与累计口径算法不同**：按日数的是 `conversation_turns` 行数（按 `started_at` 归日），而 `/v1/stats/overview` 的累计口径是 `SUM(conversations.turn_count)`；二者可能因中断 / 崩溃轮次存在偏差，上线后需对账。

## 测试

- **后端**：`cd backend && pytest`（pytest-asyncio 配置见 `pyproject.toml`；单测连真实 PostgreSQL，自动建独立测试库 `dap_test`；分模块统计用例见 `backend/tests/test_module_stats.py`）。
- **前端**：`cd frontend && npm run lint`（eslint `--max-warnings 0`）；`npm run build`（`tsc -b && vite build`，产物在 `dist/`）。

## 说明

- 技能目录不 bake 进主镜像：`docker-compose.yml` 将 `./skills` 只读挂载为 `/skills`（唯一技能挂载点：平台读取，按 `session_type` 打包经 put_archive 注入容器技能目录），更新 `skills/` 即时生效。
- 池容器挂载 `/var/run/docker.sock`（仅 backend 容器）：预暖池创建 oh 会话容器所需。**docker.sock 等同于 root 权限**，请确保 backend 容器仅在内网可信网络可达，或经 docker-socket-proxy 收紧权限。
- 会话产物登记强制走 S3 兼容存储（同一 MinIO，`STORAGE_KIND=s3`）：容器内工作区/视频目录均为可丢弃运行态，重启不丢数据。
- 用户身份：后端信任 `X-User-Login-Name` 头（GUIP SDK 或 URL `?User=xxx` 传递），数据按 `login_name` 隔离；头缺失返回 401。中文姓名 / 所属机构随「创建会话」请求体落库（头值字符集不支持中文）。
