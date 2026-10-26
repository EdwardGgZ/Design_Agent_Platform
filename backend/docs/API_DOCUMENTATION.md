<!-- 最后更新：2026-09-28 -->

# Design Agent Backend — API 接口文档

> 本文档基于后端代码静态分析编写，供前端开发对齐与人工复核。
>
> - 服务名称：**Design Agent Backend**
> - 版本：`0.1.0`（`app/main.py`；`/healthz` 返回的 `version` 以 `pyproject.toml` 为唯一数据源）
> - 框架：FastAPI，默认端口 `8001`（实际绑定由 uvicorn 启动器决定，compose entrypoint：单 worker）
> - 交互式文档：`/docs`（Swagger UI）、`/redoc`、`/openapi.json`（FastAPI 自带；WS 接口不出现在 OpenAPI 中）
> - 代码来源：`app/routers/sessions.py`、`app/routers/ws.py`、`app/routers/health.py`、`app/routers/saved_artifacts.py`、`app/schemas.py`、`app/config.py`、`app/models.py`、`app/security.py`、`app/deps.py`、`app/observability/metrics.py`、`app/plugins/*/router.py`

---

## 1. 全局约定

### 1.1 用户身份与数据隔离（鉴权）

本服务采用 **GUIP 平台用户身份维度**（参考 ppt_agent）：

- **REST 鉴权方式**：请求头 `X-User-Login-Name: <login_name>`（必填）标识用户。由中间件（`app/main.py`）提取到 `request.state`，经 `get_guip_user_info()` 依赖暴露。**头缺失或为空 → `401`**，响应体 `{"detail": "身份缺失：请通过 X-User-Login-Name 头传递登录名"}`；`?user_login=` 查询参数回退**仅对 GET 生效**（产物 URL 由 `<iframe>`/`<video>`/`<a download>` 浏览器导航加载时无法携带自定义头），POST / DELETE 一律要求走头部。
- **中文身份字段走 body，不走头**：HTTP 头值字符集仅 ISO-8859-1，中文姓名 / 机构名放进头会被浏览器直接拒绝（`Failed to execute 'set' on 'Headers'`，请求根本发不出去）。因此 `user_name` / `linked_org_name` 只在 **POST `/v1/sessions`** 的请求体中传递并落库（`SessionCreateRequest`），其余端点一律不需要；`X-User-Name` / `X-Linked-Org-Name` 头仅作旧客户端兼容兜底。
- **WebSocket 鉴权方式**：浏览器 WS 握手无法自定义请求头，身份走查询参数 `?user_login=<login_name>`（必填，`min_length=1`）。归属不匹配时发送 `error` 帧后以关闭码 `3003` 关闭连接。
- **数据隔离**：所有会话按 `login_name` 维度隔离（列表过滤、详情/轮次/产物/收藏的归属校验）；访问他人会话一律 `404`（不泄露存在性），收藏类接口为 `403`。
- **豁免路径**：`/healthz`、`/readyz`、`/metrics`（中间件直接放行，无身份要求）。
- **前端职责**：`login_name` 由前端统一获取并注入（URL `?User=xxx` > GUIP SDK > localStorage 三级解析），**不再降级 `'local-dev'`**：三者都拿不到即视为无身份，前端阻断挂载、请求不带身份头，后端返回 401。后端不做 body 兜底。

### 1.2 CORS

`CORS_ORIGINS`（逗号分隔显式来源）控制；默认空 => 不允许跨域。仅配置了显式来源时启用 `allow_credentials`。允许方法 `GET/POST/DELETE/OPTIONS`，允许头 `X-User-Login-Name`/`X-User-Name`/`X-Linked-Org-Name`/`Content-Type`（后两者仅旧客户端兼容）。

### 1.3 配额与准入

| 机制 | 规则 | 超限响应 |
| --- | --- | --- |
| 用户每日配额 | 每用户每日（UTC 日历日）最多创建 `TENANT_MAX_DAILY`（默认 `200`）个会话；设为 `0` 关闭 | `403` `{"code": "daily_quota_exceeded", "message": "今日会话配额已用尽"}` |
| 用户并发配额 | 每用户最多 `TENANT_MAX_CONCURRENT`（默认 `1`）个 live 会话。**创建时自动让位**：配额满时先尝试停用本用户最久空闲的 live 会话（`yield_for_login`，快照可恢复为 COLD）并重试一次；无可让位（如旧会话正在执行 turn）才拒绝 | `429` `{"detail": "并发会话配额已用尽"}` |
| 节点容量 | 单节点最多 `WARM_POOL_SIZE`（默认 `3`，container 模式固定 `16`）个 live 后端 —— 准入上限与池容量自动一致，无独立配置。满时进入 FIFO 准入队列（`POOL_QUEUE_SIZE` 默认 `32`，等待上限 `POOL_QUEUE_TIMEOUT` 默认 `15s`）；`POOL_QUEUE_SIZE=0` 时退化为快速失败 | `503` + `Retry-After` 头（队满/超时）或 `503` `{"detail": "节点容量已满"}` |
| 后端启动失败 | oh 进程/容器无法拉起（如模型网关凭证缺失） | `503` `{"code": "backend_start_failed", "message": "..."}` |

> `LoginQuotaExceeded`（并发满且无法让位）在 WS 恢复路径表现为 `error` 帧 `code=QUOTA_EXCEEDED` + close `3001`（见 §3.1）。

### 1.4 通用错误响应结构

FastAPI 标准结构：`{"detail": "..."}`；参数校验失败（`422`）时 `detail` 为数组（`loc`/`msg`/`type`）。配额/业务类错误使用结构化 `detail` 对象（`{"code": ..., "message": ...}`），客户端按 `code` 区分而非文本匹配。

### 1.5 枚举（`app/models.py`）

**`SessionStatus`**（仅四个真实写入路径的生命周期态；删除由独立 `deleted` 布尔标记承载，不污染 `status`）：

| 值 | 含义 |
| --- | --- |
| `creating` | 创建中（默认初始态） |
| `live` | 主 agent 进程/容器已启动，可交互 |
| `cold` | 无活跃容器（含停用/驱逐/启动恢复失败后的可重试态），可通过 activate / resume 复活 |
| `closed` | 显式关闭 / 已终结 |

**`SessionType`**（会话创建时选定，不可切换）：

| 值 | 技能 |
| --- | --- |
| `design-taste-frontend` | UI 原型设计 |
| `drawio-skill` | DrawIO 架构图设计 |
| `hyperframes` | 宣传视频生成 |
| `minimax-h3-prompt-writing` | **已废弃**（能力已剥离至 VideoClaw 项目；枚举仅为可读存量会话保留，创建会话不再支持） |

**`TurnStatus`**：

| 值 | 含义 |
| --- | --- |
| `running` | 执行中 |
| `completed` | 完成 |
| `failed` | 失败 |
| `interrupted` | 被中断 |
| `timed_out` | 超时（单轮超时默认 900s） |

### 1.6 `extra_args` / `extra_oh_args` 白名单（`app/security.py`）

- 两个字段都经 `vet_extra_args` 校验：**参数成对出现**（偶数位为参数名，奇数位为值）；参数名必须在白名单内；值不可为空、不可以 `-` 开头、不可含空白（防注入）。非法返回 `422`。
- 白名单：`--model`、`--base-url`、`--api-url`、`--api-format`、`--api-key`、`--max-turns`、`--provider`、`--verbose`、`--debug`、`--log-level`、`--system-prompt`、`--append-system-prompt`。
- 服务端固定注入、客户端不可覆盖：`--permission-mode`、`--cwd`、`--api-key`、`--resume`、`--backend-only`（注入的模型 API Key 为服务端密钥，不落库）。

### 1.7 生命周期参数（可影响前端交互设计）

| 环境变量 | 说明 | 默认值 |
| --- | --- | --- |
| `IDLE_GRACE_SECONDS` | 零 WS 连接后的重连宽限期；宽限内回连则取消驱逐。到点后空闲会话驱逐到 COLD，运行中轮次按 `DETACHED_TURN_KEEP_RUNNING` 决定是否后台继续 | `8` |
| `DETACHED_TURN_KEEP_RUNNING` | 关页后若轮次仍在生成：`true` 保持后台继续到终态再驱逐；`false` 回退旧语义（宽限到点即中断 + 驱逐） | `true` |
| `DETACHED_TURN_MAX_SECONDS` | 单个后台轮次最长执行时间；`0` = 不额外限制（仅受 `TURN_TIMEOUT_SECONDS` 约束），`>0` 时到点中断并定格可恢复的中断状态 | `0` |
| `NO_ACTIVITY_EVICT_SECONDS` | 「页面仍打开但无真实交互」驱逐阈值（WS 心跳不算活跃，仅 submit/approve 刷新） | `300` |
| `SESSION_TTL_SECONDS` | 会话总生存期上限 | `86400` |
| `TURN_TIMEOUT_SECONDS` | 单轮超时（超时杀进程组） | `900` |
| `MAX_TURNS_PER_SESSION` | 单会话最大轮次，超出后 submit 收到 `turn_error`（单会话工具过程明细随轮次增长，故控制在 50） | `50` |
| `APPROVAL_TIMEOUT_SECONDS` | 审批/提问未回复超时 → 视为拒绝（`turn_error` code=`approval_timeout`） | `300` |
| `SESSION_DEAD_SECONDS` | 重连截止窗口（重度降级后超时彻底关闭 WS） | `60` |
| `RECOVERY_MAX_RETRIES` / `RECOVERY_RETRY_DELAY_SECONDS` | COLD 会话恢复最大重试次数 / 间隔 | `3` / `2.0` |
| `BACKEND_EVENT_MAX_BYTES` | 单条后端事件 payload 上限，超限拒绝解析并转入诊断日志流 | `1048576`（1 MiB） |

---

## 2. 会话接口（`/v1/sessions`）

Router 前缀：`/v1/sessions`，tag：`sessions`。**所有端点需要 `X-User-Login-Name` 头（缺失 401），按用户隔离。**

### 2.1 技能 / 模型类型查询

#### GET `/v1/sessions/skill-types`

- **成功状态码**：`200 OK`
- **说明**：返回所有可用的设计技能类型（供前端技能选择下拉框）。

**响应体**（`SkillTypeInfo[]`）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `type` | string | 技能类型（即 `session_type` 取值） |
| `display_name` | string | 展示名（如「页面设计」） |
| `description` | string | 描述 |
| `default_permission_policy` | string | 默认权限策略（`full_auto`） |

#### GET `/v1/sessions/model-types`

- **成功状态码**：`200 OK`
- **说明**：可选模型列表（`MODELS` 注册表，按 `--model` 名称路由）；`value` 即传给 oh 的 `--model` 名称。每个模型可携带独立 `base_url` —— 不同模型可共用同一 URL（同一网关多模型），也可各自独立指向不同提供商（如 DeepSeek 与 GLM 官方 API）。

**响应体**（`ModelTypeInfo[]`）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `value` | string | 模型名（注入 `extra_oh_args: ["--model", value]`） |
| `label` | string | 展示名 |
| `description` | string | 描述 |
| `base_url` | string \| null | 该模型对应的网关地址（不含密钥）；多网关模式下各模型可能不同 |

### 2.2 创建会话

- **请求路径**：`POST /v1/sessions`
- **成功状态码**：`201 Created`

#### 请求体结构（`SessionCreateRequest`）

| 字段 | 类型 | 是否必填 | 默认值 | 约束 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `session_type` | string | 是 | — | 见 §1.5 `SessionType` | 会话使用的设计技能 |
| `permission_policy` | string | 否 | `"full_auto"` | 正则 `^(full_auto\|default)$` | `full_auto` 全自动；`default` 审批需客户端应答 |
| `extra_args` | string[] | 否 | `[]` | 最多 50 项，白名单校验（§1.6） | 转发给 oh 的额外参数 |
| `extra_oh_args` | string[] | 否 | `[]` | 最多 50 项，白名单校验（§1.6） | 同 `extra_args`，后端与前者合并（模型切换通道：`["--model", "<name>"]`） |

#### 请求体示例

```json
{
  "session_type": "drawio-skill",
  "permission_policy": "full_auto",
  "extra_oh_args": ["--model", "deepseek-v4-pro"]
}
```

#### 响应体结构（`SessionResponse`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | UUID | 会话主键（路由参数 `sid` 用此值） |
| `status` | SessionStatus | 会话状态（创建成功为 `live`） |
| `session_type` | SessionType | 技能类型 |
| `permission_policy` | string | 权限策略 |
| `title` | string \| null | 用户自定义会话标题（`PATCH /v1/sessions/{sid}` 写入）；`null` = 未重命名，前端回退首轮 prompt / 「新会话」占位 |
| `model` | string \| null | 会话当前使用的模型（`extra_args` 中的 `--model`；`null` 表示未指定，容器回退默认模型）。运行时 `/model` 切换后随之变化 |
| `turn_count` | integer | 已完成轮次数 |
| `session_id` | string \| null | OpenHarness 原生快照 ID（内部 resume/MinIO 存档用，**不能**作为路由参数） |
| `created_at` | datetime | 创建时间 |
| `last_active_at` | datetime | 最后活跃时间 |
| `ws_url` | string \| null | WS 连接路径 `/v1/sessions/{sid}/ws`；`closed` 状态为 `null` |
| `read_only` | boolean | `closed` 或已软删除的会话为 `true`（仅可查看历史） |
| `login_name` / `user_name` | string | 用户身份回显 |

#### 状态码说明

| 状态码 | 含义 |
| --- | --- |
| `201` | 创建成功 |
| `401` | 身份头缺失/为空 |
| `403` | 每日配额超限（`{"code": "daily_quota_exceeded", ...}`，UTC 日起算） |
| `422` | 请求体校验失败（含 `session_type` 非法、`extra_args` 越权） |
| `429` | 并发配额已满且无可让位会话（`{"detail": "并发会话配额已用尽"}`） |
| `503` | 容量满且排队超时/队满（带 `Retry-After`）、队列禁用时容量满、或后端启动失败（`backend_start_failed`） |

> 并发让位语义：默认 `TENANT_MAX_CONCURRENT=1` 下，新建会话会先停用本用户空闲的旧会话（转 COLD，快照保留可切回），无需手动关闭；仅当旧会话正在执行 turn 时才返回 429。

---

### 2.3 会话列表

- **请求路径**：`GET /v1/sessions`
- **成功状态码**：`200 OK`
- **说明**：当前用户（按 `login_name`）的会话列表（不含已软删除），按 `created_at` **倒序**分页。用于「会话历史/切换」侧栏。

#### 请求参数

| 参数 | 位置 | 类型 | 是否必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `status` | query | SessionStatus | 否 | — | 按状态过滤（如 `?status=cold`） |
| `session_type` | query | SessionType | 否 | — | 按技能类型过滤（如 `?session_type=design-taste-frontend`），前端各能力域只展示本域会话 |
| `limit` | query | integer | 否 | `20` | 每页条数，1~100 |
| `offset` | query | integer | 否 | `0` | 偏移量（≥0） |

#### 响应体结构（`SessionListResponse`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `items` | SessionSummary[] | 会话摘要列表 |
| `total` | integer | 过滤条件下的总条数 |
| `limit` / `offset` | integer | 回显生效的分页参数 |

**`SessionSummary`**：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `session_id` | UUID | 会话 ID |
| `status` | SessionStatus | 内部状态（仅供展示；**前端决策请只用 `resumable`/`read_only`**） |
| `session_type` | SessionType | 技能类型 |
| `title` | string \| null | 展示标题：优先用户自定义标题（`PATCH` 重命名），否则回退首轮 prompt 截断 80 字符（页内一次批量查询）；两者皆无（0 轮且未重命名）为 `null` |
| `turn_count` | integer | 已完成轮次数 |
| `model` | string \| null | 会话当前使用的模型（同 `SessionResponse.model`），供切换会话时回显下拉 |
| `resumable` | boolean | 是否可通过 activate / 连 WS resume 继续对话（非只读即 true） |
| `read_only` | boolean | 是否只读（`closed` 或已软删除，仅可查历史） |
| `created_at` / `last_active_at` | datetime | 创建 / 最后活跃时间 |
| `login_name` / `user_name` | string | 用户身份回显 |

#### 状态码说明

| 状态码 | 含义 |
| --- | --- |
| `200` | 成功（无会话时 `items=[]`、`total=0`） |
| `401` | 身份头缺失/为空 |
| `422` | 查询参数校验失败 |

> 用户隔离：仅返回当前用户（`login_name`）的会话，他人会话不出现在列表里。

---

### 2.4 会话详情

- **请求路径**：`GET /v1/sessions/{sid}`
- **成功状态码**：`200 OK`
- **响应体**：同 `SessionResponse`（见 2.2）。

| 状态码 | 含义 |
| --- | --- |
| `200` | 成功 |
| `401` | 身份头缺失/为空 |
| `404` | 会话不存在或不属于当前用户（`{"detail": "会话未找到"}`） |
| `422` | `sid` 非合法 UUID |

---

### 2.5 关闭（软删除）会话

- **请求路径**：`DELETE /v1/sessions/{sid}`
- **成功状态码**：`200 OK`
- **说明**：软删除——释放底层容器/进程资源、清理 MinIO 产物与会话归档，但**保留对话记录与元数据**（DB 行仅置 `deleted=true`，`status` 保持原生命周期值不变）。已删除会话默认隐藏于列表，按 id 直接访问仍为只读。

#### 响应体结构（`DeleteResponse`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `session_id` | UUID | 会话 ID |
| `status` | SessionStatus | 原生命周期状态（**不变**） |
| `deleted` | boolean | 固定 `true`（删除的权威信号） |
| `message` | string | 固定 `"会话已删除"` |

| 状态码 | 含义 |
| --- | --- |
| `200` | 删除成功 |
| `401` | 身份头缺失/为空 |
| `404` | 会话不存在或不属于当前用户 |
| `422` | `sid` 非合法 UUID |

---

### 2.6 提交一轮对话（REST 兜底，非流式）

- **请求路径**：`POST /v1/sessions/{sid}/turns`
- **成功状态码**：`200 OK`
- **说明**：无 WS 场景的兜底接口，**同步阻塞**至该轮完成后一次性返回；实时流式请使用 WS（§3）。要求会话已在本节点 live（COLD 会话需先 `POST /activate` 或通过 WS resume 复活）。

#### 请求体结构（`TurnSubmitRequest`）

| 字段 | 类型 | 是否必填 | 默认值 | 约束 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `text` | string | 是 | — | 长度 1~32000 | 用户输入文本 |
| `permission_mode` | string | 否 | `null` | 正则 `^(full_auto\|default)$` | 随轮次静默切换执行策略（内部下发 `/permissions set`，不回显前端） |

#### 响应体结构（`TurnResponse`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `turn_id` | UUID | 轮次 ID |
| `turn_index` | integer | 轮次序号（会话内递增） |
| `status` | TurnStatus | 轮次状态 |
| `prompt` | string | 用户输入 |
| `assistant_text` | string \| null | 助手完整回复文本 |
| `error_message` | string \| null | 错误信息 |
| `has_artifact` | boolean | 该轮是否产出作品级产物（镜像 WS `turn_complete` 帧标记） |
| `started_at` | datetime | 开始时间 |
| `finished_at` | datetime \| null | 结束时间 |

#### 状态码说明

| 状态码 | 含义 |
| --- | --- |
| `200` | 该轮完成 |
| `401` | 身份头缺失/为空 |
| `404` | 会话不存在或不属于当前用户 |
| `409` | `{"detail": "会话未活跃；请通过 WebSocket 重连"}`（不在本节点 live）或 `{"detail": "当前正在处理对话轮次"}`（单写者） |
| `422` | 参数/请求体校验失败 |
| `502` | 该轮出错（`turn_error`，如超时/后端进程退出）或未正常完成 |

---

### 2.7 轮次历史列表（回显）

- **请求路径**：`GET /v1/sessions/{sid}/turns`
- **成功状态码**：`200 OK`
- **说明**：按 `turn_index` 升序返回历史轮次，游标分页。用于切换会话时先回显历史对话；`closed`/已删除会话**依然可读**（只读历史）。

#### 请求参数

| 参数 | 位置 | 类型 | 是否必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `sid` | path | UUID | 是 | — | 会话 ID |
| `after_index` | query | integer | 否 | `-1` | 游标：只返回 `turn_index > after_index` 的轮次（默认从头） |
| `limit` | query | integer | 否 | `50` | 每页条数，1~200 |

#### 响应体结构（`TurnListResponse`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `items` | TurnResponse[] | 轮次列表（字段同 2.6，含 `has_artifact` 批量标记） |
| `total` | integer | 该会话的轮次总数（不受游标影响，用于判断是否还有下一页） |

#### 状态码说明

| 状态码 | 含义 |
| --- | --- |
| `200` | 成功 |
| `401` | 身份头缺失/为空 |
| `404` | 会话不存在或不属于当前用户 |
| `422` | 参数校验失败 |

---

### 2.8 下载轮次产物

- **请求路径**：`GET /v1/sessions/{sid}/turns/{idx}/artifact`
- **成功状态码**：`200 OK` / `206 Partial Content`
- **说明**：支持 HTTP Range 分段下载；`Content-Type` 按产物扩展名推断（html/svg/png/mp4/webm/jpg），不再固定 `video/mp4`。

#### 请求参数

| 参数 | 位置 | 类型 | 是否必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `sid` | path | UUID | 是 | — | 会话 ID |
| `idx` | path | integer | 是 | — | 轮次序号 |
| `mode` | query | string | 否 | — | `source`：以文本返回源码（供预览面板「源码」tab；二进制产物返回 415）；`stream`：`Content-Disposition: inline`（供 `<iframe>`/`<video>`/`<img>` 内嵌渲染） |
| `Range` | header | string | 否 | — | 如 `bytes=0-1023`、`bytes=-500` |

#### 响应说明

- 二进制/文本流，非 JSON。`Content-Disposition`：默认 `attachment; filename="{文件名}"`（文件名 sanitize：`[\w\-.]` 之外字符替换为 `_`，防响应头注入）；`mode=stream` 时为 `inline`。
- 响应头：`Accept-Ranges: bytes`、`Content-Length`；Range 请求附 `Content-Range` 且状态码 `206`。
- `mode=source` 仅适用于文本类产物（html/svg 等），`mp4` 等二进制返回 `415`。

#### 状态码说明

| 状态码 | 含义 |
| --- | --- |
| `200` | 完整文件流 |
| `206` | Range 分段返回 |
| `401` | 身份头缺失/为空 |
| `404` | 会话不存在 / 产物记录不存在（`{"detail": "产物未找到"}`）/ 存储文件缺失（`{"detail": "产物文件未找到"}`） |
| `415` | `mode=source` 请求二进制产物 |
| `422` | `sid`/`idx` 类型校验失败 |

---

### 2.9 会话激活 / 停用（预暖池）

预暖池模式下，会话容器常驻池中；COLD 会话复活与 LIVE 会话释放通过以下两个端点显式管理：

#### POST `/v1/sessions/{sid}/activate`

- **说明**：激活 COLD 会话——从 MinIO 加载工作空间并分配预暖池容器。返回更新后的 `SessionResponse`（含 `ws_url`）。
- **幂等**：会话已在 supervisor 中存活时直接返回当前元数据。

| 状态码 | 含义 |
| --- | --- |
| `200` | 激活成功（返回 `SessionResponse`） |
| `401` | 身份头缺失/为空 |
| `404` | 会话不存在或不属于当前用户 |
| `409` | 会话非 COLD 状态（`{"detail": "无法激活处于 <status> 状态的会话"}`） |
| `503` | 池内无可用容器 / 后端启动失败（`backend_start_failed`） |

#### POST `/v1/sessions/{sid}/deactivate`

- **说明**：停用 LIVE 会话——先终止 oh 子进程，再把工作空间保存到 MinIO（补写 `turns.json` 使归档与 SessionStore 格式一致），最后释放容器归还预暖池，状态收敛为 **COLD**（可恢复，区别于 DELETE 的终结态）。
- **响应体**：成功 `{"session_id": "<sid>", "status": "deactivated"}`；归档失败 `{"session_id": "<sid>", "status": "deactivate_failed", "failed_stages": ["artifacts"|"metadata"|"requirement-docs"|"session-state"], "detail": "存档保存失败"}`

| 状态码 | 含义 |
| --- | --- |
| `200` | 停用成功（四段归档全部成功） |
| `401` | 身份头缺失/为空 |
| `404` | 会话不存在或不属于当前用户 |
| `409` | 会话未活跃（`{"detail": "会话未活跃"}`） |
| `500` | 归档任一段失败（容器内保留现场，不复位为 IDLE；调用方应销毁并重建该容器而非复用） |

---

### 2.10 MinIO 会话归档查询

#### GET `/v1/sessions/{sid}/minio-history`

- **说明**：读取会话的 MinIO 归档信息（元数据 + 对话轮次可用性），前端用于激活前显示会话预览。归档 key 以 OpenHarness 原生 `session_id` 为准（容器侧存档 key 一致）。

**响应体**：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `session_id` | string | 路由 sid |
| `session_type` | string | 技能类型 |
| `created_at` | string \| null | 创建时间 ISO-8601 |
| `status` | string | 会话状态 |
| `turn_count_db` | integer | DB 内轮次数 |
| `minio_archive` | object | `{"available": bool, "archived_at"?, "turn_count_archive"?, "workspace_restored"?, "session_type"?}`；MinIO 未配置时 `{"available": false, "error": "MinIO 未配置"}` |

#### GET `/v1/sessions/minio-sessions`

- **说明**：直接从 MinIO 列出当前用户的所有已归档会话（绕过数据库），用于发现已归档但未记录在本地 DB 的会话。MinIO 未配置时返回 `[]`。
- **响应体**：`SessionStore.list_sessions(login_name)` 结果（对象数组，结构见 `/openapi.json` 运行时为准）。

---

### 2.11 重命名会话

- **请求路径**：`PATCH /v1/sessions/{sid}`
- **成功状态码**：`200 OK`
- **说明**：写入用户自定义会话标题（纯展示名，不影响对话内容 / 容器资源 / WS 通道 / 生命周期状态）。归属校验复用会话归属规则（他人会话 404，不泄露存在性）；只读（`closed` / 已软删除）会话同样可重命名，便于整理历史存档列表。标题去除前后空白后为空串时，视为**清除自定义标题**（列表 / 详情回退首轮 prompt，等价于恢复默认）。

#### 请求体结构（`SessionRenameRequest`）

| 字段 | 类型 | 是否必填 | 约束 | 说明 |
| --- | --- | --- | --- | --- |
| `title` | string | 是 | 长度 ≤ 100（前后空白自动去除） | 新标题；去空白后为空串 = 恢复默认标题 |

请求示例：

```json
{ "title": "首页改版方案 v2" }
```

#### 响应体结构

同 `SessionResponse`（见 2.2），`title` 为写入后（或清除后为 `null`）的值。

| 状态码 | 含义 |
| --- | --- |
| `200` | 重命名成功 |
| `401` | 身份头缺失/为空 |
| `404` | 会话不存在或不属于当前用户（`{"detail": "会话未找到"}`） |
| `422` | `sid` 非合法 UUID 或请求体校验失败（`title` 缺省 / 超 100 字符） |

---

## 3. WebSocket 实时交互接口

### 3.1 会话 WS 连接

- **请求路径**：`WS /v1/sessions/{sid}/ws`（`ws://` 或 `wss://`）
- **身份**：查询参数 `user_login`（必填，`min_length=1`）；缺失由 FastAPI 校验拒绝（`422`）
- **说明**：实时流式对话通道，单会话多连接广播（turn 流帧发给该会话所有存活连接，断线重连兜底）。

#### 请求参数

| 参数 | 位置 | 类型 | 是否必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `sid` | path | UUID | 是 | — | 会话 ID |
| `resume` | query | boolean | 否 | `false` | `false`：全新会话（POST /sessions 后连接）；`true`：重连现有会话（激活 COLD / 热重连） |
| `user_login` | query | string | 是 | — | 用户登录名（与 REST 的 `X-User-Login-Name` 对应） |

> 其他查询参数（如前端遗留的 `last_turn_index`）后端**不消费**（FastAPI 忽略未知参数）：断线补发已由「turn 流帧广播 + 心跳保活」机制取代，无需客户端游标。

#### 连接语义（按状态分支）

| 场景 | 行为 |
| --- | --- |
| 本地 live 且归属匹配 | 直接桥接（`attach_ws` 登记，会话进入 HOT 并取消空闲计时） |
| 本地无此会话 + `resume=true` + COLD | 自动恢复（`create_session_from_existing`，最多 `RECOVERY_MAX_RETRIES=3` 次、间隔 `2s`）；0 轮无快照自动回退全新拉起 |
| 本地无此会话 + `resume=false` + COLD | `error` 帧 `code=SESSION_COLD`（`"会话未活跃，请先调用 POST /v1/sessions/{sid}/activate"`）+ close `3001` |
| 本地无此会话 + 非 COLD | `error` 帧 `"会话未处于可恢复状态"` + close `3001` |
| 本地 live 但归属不匹配 | `error` 帧 `"无权访问该会话"` + close `3003` |
| `resume=true` 且 live 已为 COLD（停用/驱逐后） | 同 COLD 分支 re-arm 复活 |

**连接生命周期**：连接退出自动 detach；无连接且过 `IDLE_GRACE_SECONDS`（默认 8s）宽限期后，空闲会话由 supervisor 自动驱逐释放槽位；若此时轮次仍在生成，默认（`DETACHED_TURN_KEEP_RUNNING=true`）保持后台继续，跑完后走同一宽限期回收，可通过 `DETACHED_TURN_MAX_SECONDS` 设置整体上限；设为 `false` 则回退为「到点中断 + 驱逐」。`resume=true` 且会话重度降级时启动重连截止倒计时（`SESSION_DEAD_SECONDS=60s`，超时 close `1001` reason `"重连截止已过"`）。后台运行期间重开页面可重新接入，`pump_ready` 会下发 `session_ready{turn_active:true}`。

**轮次终态迁移（CAS）**：轮次终态只能从 `running` 迁移一次。用户中断（WS `interrupt` 帧、`deactivate?force=true`、宽限到点后台上限）与事件泵收尾都经
`UPDATE conversation_turns SET ... WHERE id = :id AND status = 'running'` 写入：

- CAS 胜出（rowcount=1）的一方才是本轮终态写入者，在同一事务内完成产物登记与轮次索引前进，且只做一次；中断先赢时产物同样登记，不会丢预览/下载入口。
- CAS 让位（rowcount=0）的一方不改状态、不重复登记、不叠加索引，并按 DB 实际终态生成 `turn_complete` 帧（`interrupted` 与 DB 一致）；已 COMPLETED 的轮次不会被后续中断伪造成 INTERRUPTED，也不会写入伪恢复上下文。
- 会话日志（`data/logs/{sid}.log`）可审计每次裁决：`[turn] 覆盖为中断`（RUNNING 中被中断）、`[turn] 回写轮次终态`（内存已终态、DB 卡 running 的兜底）、`[turn] 跳过中断覆盖 reason=db_terminal|cas_lost`（已完成不被伪造成中断）、`[turn] 终态写入让位`；均含轮次号、前后状态、`finished_at` 与 rowcount。

#### 客户端 → 服务端消息（JSON 文本帧）

| `type` | 字段 | 说明 |
| --- | --- | --- |
| `submit` | `text: string`（必填，非空）、`permission_mode?: string`（`full_auto`/`default`，静默切换执行策略） | 提交一轮输入；已有轮次进行中时收到 `busy` 帧 |
| `approve` | `request_id: string`（必填）、`allowed: bool`（默认 `false`）、`reply?: string`（仅限 `"once"`/`"always"`/`"reject"`）、`answer?: string`（提问弹窗回答） | 响应审批/提问请求；超时未答默认拒绝（`APPROVAL_TIMEOUT_SECONDS=300`） |
| `retry` | — | 请求重连（服务端 close `1001` reason `"客户端请求重连"`，客户端重新协商） |
| `ping` | — | 心跳，服务端回 `{"type": "pong", "ts": ...}` |

非法 JSON → `{"type": "error", "message": "无效的 JSON"}`；`submit` 空文本 → `{"type": "error", "message": "文本不能为空"}`；未知 `type` 仅记日志（不报错）。

#### 服务端 → 客户端帧（JSON）

| `type` | 字段 | 说明 |
| --- | --- | --- |
| `session_ready` | `turn_active?: bool` | 会话就绪（连接建立后、首轮前下发；连接时若容器未就绪则阻塞等待 ready 事件）。`turn_active: true` 表示重连时会话已有轮次在执行，前端应保持「执行中」状态（停止按钮可用） |
| `heartbeat` | `ts` | 半开连接探测：30s 无入站消息发送；客户端无响应连续 3 次判定断开并释放连接 |
| `busy` | — | 并发提交被拒（单写者约束） |
| `delta` | `text`、`turn_index`、`final?: true` | 助手增量文本；`final: true` 为权威全文覆写（前端 replace，禁止拼接） |
| `tool_start` | `tool_name`、`tool_input`、`turn_index` | 工具调用开始 |
| `tool_end` | `tool_name`、`output`、`is_error`、`turn_index` | 工具调用结束 |
| `todo` | `todo_markdown`、`turn_index` | TODO 列表更新 |
| `approval_request` | `request_id`、`modal`（原始弹窗对象）、`turn_index` | 需客户端以 `type=approve` 应答 |
| `turn_complete` | `turn_index`、`has_artifact?: bool`、`interrupted?: bool` | 轮次完成（含产物标记，前端实时刷新预览） |
| `turn_error` | `message`、`turn_index?`、`has_artifact?: bool`、`code?: string` | 轮次错误；`code=approval_timeout` 表示审批超时视为拒绝（结构化，无需文本匹配） |
| `session_evicted` | `reason: "no_activity"` | 「无操作驱逐」通知（`NO_ACTIVITY_EVICT_SECONDS=300` 无真实交互后）；随后 close `4001`，前端应冻结自动重连，用户下次提交时按需 resume 唤醒 |
| `pong` | `ts` | 心跳应答 |
| `error` | `message`、`code?` | 协议级错误/准入错误；`code` 取值：`SESSION_COLD`（需先 activate）、`QUOTA_EXCEEDED`（并发配额超限） |
| `event` | `event`（原始事件）、`turn_index` | 未知后端事件透传（健壮性兜底） |

> ⚠️ **超大事件保护**：单条后端事件 payload 超过 `BACKEND_EVENT_MAX_BYTES`（默认 1 MiB）时不会作为任何帧下发，截断后转入服务端诊断日志流。

#### 连接关闭码

| 关闭码 | reason | 含义 |
| --- | --- | --- |
| `3001` | （多种） | 会话未找到 / 未处于可恢复状态 / 恢复失败（重试耗尽）/ 并发配额超限（先发 `error` 帧 `code=QUOTA_EXCEEDED`）/ COLD 未激活（先发 `error` 帧 `code=SESSION_COLD`）/ 会话已释放 |
| `3003` | — | 无权访问该会话（归属不匹配，先发 `error` 帧） |
| `4001` | `no_activity_evicted` | 无操作驱逐（先发 `session_evicted` 帧） |
| `4403` | `会话已关闭` | 会话已从 supervisor 释放（终态，前端停止自动重连） |
| `1001` | `重连截止已过` / `客户端请求重连` | 重连截止倒计时到期 / 客户端主动 retry |
| `1011` | — | 内部桥接异常 |

#### 典型交互时序

```
Client                            Server
  |--- WS connect (?resume=true&user_login=...) -->|
  |<-- {"type":"session_ready"} -------------------|
  |--- {"type":"submit","text":"..."} ------------>|
  |<-- delta / tool_start / tool_end / todo -------|   # 流式
  |<-- {"type":"approval_request",...} ------------|   # default 策略
  |--- {"type":"approve","request_id":...,"allowed":true} -->|
  |<-- {"type":"turn_complete","turn_index":N} ----|
```

### 3.2 历史会话切换流程（会话历史侧栏）

1. **列表**：`GET /v1/sessions` 拉取会话列表，用 `resumable`/`read_only` 决定每项可否点击切换/仅只读（不要自行解读 `status`）。
2. **回显**：点击目标会话后先 `GET /v1/sessions/{sid}/turns` 分页回显历史对话（只读会话到此为止）。
3. **激活/连 WS**：`resumable=true` 时调用 `POST /v1/sessions/{sid}/activate`（COLD）或直接连 `WS /v1/sessions/{sid}/ws?resume=true`（activate 与 resume 二选一，resume 内部自带 re-arm）：
   - COLD 且未 activate → 收到 `error` 帧 `code=SESSION_COLD`；
   - 并发配额满但旧会话空闲 → 创建/恢复路径自动让位（旧会话转 COLD，快照保留）；
   - 旧会话正在执行 turn → `error` 帧 `code=QUOTA_EXCEEDED` + close `3001`。
4. **就绪**：收到首帧 `session_ready` 后即可继续 `submit`；来回切换时另一侧自动变 COLD（历史不丢）。

---

## 4. 个人空间接口（作品收藏 / 任务统计）

Router 前缀：`/v1`，tag：`saved-artifacts`。**均需 `X-User-Login-Name` 头。**

> 业务口径：完成数 = 用户所有未软删会话里成功产出的作品级产物数（`turn_artifacts` 行数，后端聚合）；收藏数 = `saved_artifacts` 行数。收藏采用「引用 + 转存」：保存时把物理文件从原 `storage_key` 深拷贝到独立 `artifact/{artifact_id}/...` 路径，原会话软删清 MinIO 时不影响已收藏作品。

### 4.1 收藏作品

- **请求路径**：`POST /v1/artifacts/{artifact_id}/save`
- **成功状态码**：`201 Created`
- **说明**：收藏作品到个人空间（**幂等**：同一用户重复收藏返回已有记录，不重复拷贝）。

#### 响应体结构（`SavedArtifactResponse`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | UUID | 收藏记录 ID |
| `artifact_id` | UUID | 原产物 ID |
| `conversation_id` | UUID \| null | 原会话 ID |
| `turn_index` | integer \| null | 轮次序号 |
| `skill` | string | 技能类型 |
| `kind` | string | 作品大类：`html` / `video` / `drawio` / `other` |
| `title` | string \| null | 标题（原文件名） |
| `saved_storage_key` | string | 收藏独立存储路径 |
| `storage_kind` | string | 存储类型（local/s3） |
| `filename` | string \| null | 文件名 |
| `file_size_bytes` | integer \| null | 文件大小 |
| `created_at` | datetime | 收藏时间 |

| 状态码 | 含义 |
| --- | --- |
| `201` | 收藏成功（或返回已有记录） |
| `401` | 身份头缺失/为空 |
| `403` | 产物不属于当前用户（`{"detail": "无权操作该产物"}`） |
| `404` | 产物/原会话不存在 |
| `502` | 收藏转存失败 |

### 4.2 取消收藏

- **请求路径**：`DELETE /v1/artifacts/{artifact_id}/save`
- **成功状态码**：`200 OK`
- **说明**：删记录 + 删用户独立路径的物理文件（**幂等**）。
- **响应体**：`{"deleted": true}` 或 `{"deleted": false}`（本就没有收藏）。

### 4.3 个人空间列表

- **请求路径**：`GET /v1/users/me/saved-artifacts`
- **成功状态码**：`200 OK`

#### 请求参数

| 参数 | 位置 | 类型 | 是否必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `limit` | query | integer | 否 | `50` | 每页条数，1~200 |
| `offset` | query | integer | 否 | `0` | 偏移量 |
| `kind` | query | string | 否 | — | 按作品大类过滤（`html`/`video`/`drawio`/`other`） |

#### 响应体结构（`SavedArtifactListResponse`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `items` | SavedArtifactResponse[] | 收藏列表（按 `created_at` 倒序） |
| `total` | integer | 总数 |
| `limit` / `offset` | integer | 回显分页参数 |

### 4.4 个人任务统计

- **请求路径**：`GET /v1/users/me/stats`
- **成功状态码**：`200 OK`
- **响应体**：`{"completed_count": <int>, "saved_count": <int>}`（完成数 / 收藏数，分开展示）。

### 4.5 个人空间 tab 计数（徽章预取）

- **请求路径**：`GET /v1/users/me/artifact-counts`
- **成功状态码**：`200 OK`
- **响应体**：`ArtifactCountsResponse`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `artifact_counts` | object | `session_type` → 该能力域产物数（未软删会话中 `artifacts` 非空的轮次数）；无产物的能力域缺省，前端按 `0` 处理 |
| `saved_count` | integer | 收藏数（`saved_at` 非空轮次数，**不过滤**会话软删——收藏文件已深拷贝独立存活） |

> 存在理由：逐能力域统计产物数需 `GET /v1/sessions` + 每会话一次
> `GET /v1/sessions/{sid}/turns`（1+N 次请求），无法在进入个人空间时预取**未点开**
> tab 的徽章数字。本端点以 2 条 SQL 一次算出全部能力域计数，供前端进页面即展示。

### 4.6 全站统计（管理员视角）

- **请求路径**：`GET /v1/stats/all`
- **权限**：管理员专属。仅 `ADMIN_LOGIN_NAMES` 环境变量（`settings.admin_login_names`，逗号分隔登录名）中的用户可读；白名单为空表示无人可读。
- **状态码**：`200 OK`；`X-User-Login-Name` 缺失 → `401`；不在白名单 → `403`（`{"detail": "需要管理员权限"}`）。

#### 响应体结构（`SiteStatsResponse`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `total_completed_count` | integer | 全站作品数（未软删会话的产物行数） |
| `total_saved_count` | integer | 全站收藏数 |
| `user_count` | integer | 有作品或收藏的用户数 |
| `by_user` | UserStatsItem[] | 按用户聚合：`login_name`/`user_name`/`completed_count`/`saved_count`（按总量倒序） |
| `by_skill` | SkillStatsItem[] | 按技能聚合：`skill`/`kind`/`completed_count`/`saved_count`（按总量倒序） |

---

## 5. 健康检查接口

Tag：`health`。**均豁免身份校验**（中间件直接放行）。

### 5.1 存活探针

- **请求路径**：`GET /healthz`
- **成功状态码**：`200 OK`（**始终 200**，依赖状态在响应体中体现）

#### 响应体结构（`HealthResponse`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `status` | string | `ok` 或 `degraded`（DB 失败时为 degraded） |
| `db` | string | `ok` / `error`（5s TTL 缓存探针） |
| `version` | string | 服务版本（pyproject.toml 唯一数据源，失败回退 `"unknown"`） |
| `openharness_bin` | string | oh 后端二进制路径（排障用） |
| `runtime` | string | 会话运行时：`process` / `container` / `warm_pool` |

#### 响应示例

```json
{ "status": "ok", "db": "ok", "version": "0.1.0", "openharness_bin": "/root/.local/bin/oh", "runtime": "warm_pool" }
```

### 5.2 就绪探针

- **请求路径**：`GET /readyz`
- **成功状态码**：`200 OK`；DB 不可用**或进程池无余量**（`live_sessions >= capacity`）时返回 `503`

#### 响应体结构（`ReadyResponse`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `status` | string | `ok` 或 `degraded` |
| `db` | string | `ok` / `error` |
| `live_sessions` | integer | 本节点 live 会话数 |
| `capacity` | integer | 本节点容量（warm_pool 模式 = `WARM_POOL_SIZE`；container 模式固定 16） |

#### 响应示例

```json
{ "status": "ok", "db": "ok", "live_sessions": 2, "capacity": 16 }
```

---

## 6. 监控指标接口

### 6.1 Prometheus 指标抓取

- **请求路径**：`GET /metrics`
- **鉴权**：无需（豁免）
- **成功状态码**：`200 OK`
- **响应体**：Prometheus 文本曝光格式，非 JSON。

#### 暴露的自定义指标

| 指标 | 类型 | 说明 |
| --- | --- | --- |
| `oh_session_live` | Gauge | 本节点 live 的 `oh --backend-only` 子进程/容器数 |
| `oh_session_turns_inflight` | Gauge | 当前正在流式输出的对话轮次数 |
| `oh_session_turn_duration_seconds` | Histogram | 单轮墙钟耗时（秒），buckets: 1~900 |
| `oh_tenant_sync_failures_total{direction}` | Counter | 租户 stage-in/out 镜像重试耗尽次数（`in`/`out`） |
| `oh_workspace_sync_failures_total{direction}` | Counter | 工作空间归档 stage-in/out 重试耗尽次数（`in`/`out`） |
| `oh_pool_backends_live` | Gauge | 池内当前占用的 live 后端槽位数 |
| `oh_pool_queue_depth` | Gauge | 准入队列当前等待请求数 |
| `oh_pool_queue_wait_seconds` | Histogram | 队内等待时长（秒），buckets: 0.1~60 |
| `oh_pool_evictions_total` | Counter | 为腾槽位被驱逐到 COLD 的会话数 |
| `oh_pool_admission_rejected_total{reason}` | Counter | 准入拒绝数（`tenant_quota`/`queue_full`/`queue_timeout`） |
| `oh_session_backend_failures_total{code}` | Counter | 后端启动（`BACKEND_START_FAILED`）/ 恢复（`RECOVERY_FAILED`）失败暴露次数 |
| `oh_session_create_duration_seconds` | Histogram | 端到端会话创建耗时（准入+恢复+后端拉起），buckets: 0.5~120 |

---

## 7. 插件路由（功能模块）

由 `app/plugins/registry.py` 自动发现并挂载（`app/main.py` 遍历 `PLUGIN_REGISTRY`）。当前三个内置插件路由均为 **Demo 骨架**（占位实现，TODO 未对接 sessions 通用接口，前端请走 `/v1/sessions`）：

| 前缀 | tags | 端点 |
| --- | --- | --- |
| `/ui` | 前端设计 | `POST /ui/create`（占位 `{"session_id": "placeholder-frontend", "status": "created"}`）、`GET /ui/templates`（`{"templates": []}`） |
| `/drawio` | DrawIO 设计 | `POST /drawio/create`（占位）、`GET /drawio/templates`（`{"templates": []}`） |
| `/video` | 视频生成 | `POST /video/create`（占位）、`GET /video/templates`（`{"templates": []}`） |

---

## 8. 接口总览

| # | 方法 | 路径 | 说明 | 身份头 | 主要成功码 |
| --- | --- | --- | --- | --- | --- |
| 1 | GET | `/v1/sessions/skill-types` | 技能类型列表 | 是 | 200 |
| 2 | GET | `/v1/sessions/model-types` | 可选模型列表 | 是 | 200 |
| 3 | POST | `/v1/sessions` | 创建会话 | 是 | 201 |
| 4 | GET | `/v1/sessions` | 会话列表（分页/过滤） | 是 | 200 |
| 5 | GET | `/v1/sessions/{sid}` | 会话详情 | 是 | 200 |
| 6 | PATCH | `/v1/sessions/{sid}` | 重命名会话（自定义标题） | 是 | 200 |
| 7 | DELETE | `/v1/sessions/{sid}` | 关闭（软删除）会话 | 是 | 200 |
| 8 | POST | `/v1/sessions/{sid}/turns` | 提交一轮对话（REST 兜底，阻塞式） | 是 | 200 |
| 9 | GET | `/v1/sessions/{sid}/turns` | 轮次历史（游标分页回显） | 是 | 200 |
| 10 | GET | `/v1/sessions/{sid}/turns/{idx}/artifact` | 下载/预览轮次产物（Range/源码） | 是* | 200/206 |
| 11 | POST | `/v1/sessions/{sid}/activate` | 激活 COLD 会话（预暖池） | 是 | 200 |
| 12 | POST | `/v1/sessions/{sid}/deactivate` | 停用 LIVE 会话（转 COLD） | 是 | 200/500 |
| 13 | GET | `/v1/sessions/{sid}/minio-history` | MinIO 归档信息 | 是 | 200 |
| 14 | GET | `/v1/sessions/minio-sessions` | 从 MinIO 直接列归档会话 | 是 | 200 |
| 15 | WS | `/v1/sessions/{sid}/ws` | 实时流式对话（submit/approve/retry/ping） | 是** | — |
| 16 | POST | `/v1/artifacts/{artifact_id}/save` | 收藏作品（幂等） | 是 | 201 |
| 17 | DELETE | `/v1/artifacts/{artifact_id}/save` | 取消收藏（幂等） | 是 | 200 |
| 18 | GET | `/v1/users/me/saved-artifacts` | 个人空间收藏列表 | 是 | 200 |
| 19 | GET | `/v1/users/me/stats` | 个人任务统计 | 是 | 200 |
| 20 | GET | `/v1/users/me/artifact-counts` | 个人空间各能力域产物计数 + 收藏数 | 是 | 200 |
| 21 | GET | `/v1/stats/all` | 全站统计（按用户/技能下钻） | 是（管理员，见 §4.6） | 200/403 |
| 22 | GET | `/healthz` | 存活探针 | 否（豁免） | 200 |
| 23 | GET | `/readyz` | 就绪探针 | 否（豁免） | 200/503 |
| 24 | GET | `/metrics` | Prometheus 指标 | 否（豁免） | 200 |

> \* 浏览器导航加载（`<iframe>`/`<video>`/`<a download>`）无法携带自定义头时可用 `?user_login=` 查询参数回退（**仅限 GET**；POST / DELETE 必须走 `X-User-Login-Name` 头）。
> \*\* WS 身份走 `?user_login=` 查询参数（握手无法自定义头），缺失 → 422。

---

## 9. 附录：人工复核提示

- 本文档基于源码静态分析，运行时以 `/openapi.json` 为准（WS 接口不出现在 OpenAPI 中）。
- 身份体系：`X-User-Login-Name` 用户身份；限流仅有每日/并发/容量三类配额；workspace 文件列表/下载接口不存在（工作空间归档走 activate/deactivate + minio-history 链路）；`SessionStatus` 四态 creating/live/cold/closed，删除由 `deleted` 标记承载。
- 会话生命周期参数（见 §1.7）可影响前端交互设计；「无操作驱逐」语义：页面开着但无真实交互（仅 WS 心跳不算）超 `NO_ACTIVITY_EVICT_SECONDS` 后收到 `session_evicted` + close `4001`，前端应冻结自动重连，下次提交时按需 resume 唤醒。
- 产物下载 `Content-Disposition`：默认 `attachment`（直链下载），`mode=stream` 为 `inline`（iframe/video/img 内嵌预览），`mode=source` 为文本源码（二进制 415）；前端预览必须带对应 mode。
- 关闭码契约以前端 `src/utils/constants.ts::WS_CLOSE_CODES` 与本文档 §3.1 为准：`1000`/`1006`（正常/异常关闭）、`1001`（服务端重连截止到期或主动关闭）、`1011`（桥接异常）、`3001`（会话 COLD / 准入被拒）、`3003`（会话归属不匹配）、`4001`（无操作驱逐）、`4400`（无效会话 ID）、`4401`（认证失败）、`4403`（会话已关闭）、`4404`（会话不存在）、`4429`（限流）、`4430`（并发配额满）、`4500`（服务端错误）、`4503`（节点容量满）。前端对未列举的关闭码按指数退避自动重连。
