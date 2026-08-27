# 方案：新增分模块使用统计接口（`GET /v1/stats/overview`）

> 目标：提供一个可通过 curl 调用的接口，返回三类计数并按模块（UI / drawio / 文生视频）拆分：
> 1. 用户访问数量（点击进入模块的次数）
> 2. session 数量（会话数）
> 3. 对话交互数量（每轮对话 +1）
>
> 文档日期：2026-08-27
> 适用范围：Design_Agent_Platform 仓库（backend=FastAPI，frontend=React+Vite）

---

## 0. 现状结论（是否已有统计）

**已有**一个站点统计端点 `GET /v1/stats/all`：

- 文件：`backend/app/routers/saved_artifacts.py:197`（`site_stats` 函数）
- 它统计的是**作品数 / 收藏数**（来自 `turn_artifacts` 与 `saved_artifacts`，按用户 / 技能下钻），**不是**本需求要的"访问数 / 会话数 / 对话轮数"。

对照本需求三项指标：

| 指标 | 现状 | 数据源 |
|---|---|---|
| 1. 用户访问数量（点击进入模块次数） | ❌ 完全没有埋点 | 需新增 |
| 2. session 数量（会话数） | 🟡 数据存在但未被统计暴露 | `Conversation` 表（按 `session_type` 分组） |
| 3. 对话交互数量（每轮对话+1） | 🟡 数据存在但未被统计暴露 | `Conversation.turn_count`（`backend/app/session/turn.py:280` 每轮递增）或 `conversation_turns` 表 |

结论：后两项"数据已具备、只缺聚合接口"；第一项"从前端到后端都还没有"，需要新增埋点 + 落表。

---

## 1. 模块映射（前端 → 后端 session_type）

定义在 `frontend/src/platform/registry.tsx:17-19`（统一的能力域清单，前端路由 / 后端 session_type 的唯一映射源）：

| 前端模块 id | route | 后端 session_type | 含义 |
|---|---|---|---|
| `ui-prototype` | `/ui` | `design-taste-frontend` | UI（原型页面设计） |
| `drawio-diagram` | `/drawio` | `drawio-skill` | drawio（流程图/架构图） |
| `video-generation` | `/video` | `hyperframes` | 文生视频 |

统计分模块时统一以 **`session_type`** 作为分组键，前端可直接传 `agent.sessionType`（registry 已暴露该字段）。

---

## 2. 接口设计

### 2.1 读取：`GET /v1/stats/overview`

- 鉴权行为见 §6 决策点。
- 响应示例：

```json
{
  "modules": [
    {"key": "ui",     "session_type": "design-taste-frontend", "access_count": 12, "session_count": 5,  "turn_count": 30},
    {"key": "drawio", "session_type": "drawio-skill",          "access_count": 8,  "session_count": 3,  "turn_count": 17},
    {"key": "video",  "session_type": "hyperframes",           "access_count": 4,  "session_count": 2,  "turn_count": 9}
  ],
  "totals": {"access_count": 24, "session_count": 10, "turn_count": 56}
}
```

- 聚合逻辑（均在 `Conversation` / 新表 `module_access_log` 上做 `group_by(session_type)`）：
  - `session_count`：`select(func.count()).select_from(Conversation).where(Conversation.deleted == False).group_by(Conversation.session_type)`
  - `turn_count`：`select(func.sum(Conversation.turn_count)).group_by(Conversation.session_type)`（推荐，简单且 `turn_count` 已每轮自增；也可用 `count(conversation_turns JOIN Conversation)` 校验）
  - `access_count`：`select(func.count()).select_from(ModuleAccessLog).group_by(ModuleAccessLog.session_type)`
- `totals` 为三项在三个模块上的求和。

### 2.2 写入（埋点所需）：`POST /v1/stats/module-access`

- 请求体：`{ "session_type": "design-taste-frontend" }`
- 行为：用 `get_guip_user_info` 提供的 `login_name` + 请求体 `session_type` 向 `module_access_log` 插入一条记录（`created_at` 默认当前时间）。
- 该接口仅服务于埋点，不作为用户直接查询入口。

---

## 3. 后端改动

### 3.1 新增数据模型 —— `backend/app/models.py`

新增表 `module_access_log`（参照同文件 `Conversation` / `ConversationTurn` 写法）：

```python
class ModuleAccessLog(Base):
    __tablename__ = "module_access_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    login_name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
```

- **无需迁移**：`backend/app/main.py:24` 启动时执行 `Base.metadata.create_all`，新表在下次启动自动创建。
- 相关已有上下文（同文件）：
  - `backend/app/models.py:88` `class Conversation`
  - `backend/app/models.py:110` `session_type` 字段
  - `backend/app/models.py:125` `turn_count` 字段
  - `backend/app/models.py:139` `deleted` 字段（软删标记，聚合时需 `where(deleted == False)`）
  - `backend/app/models.py:144` `class ConversationTurn`
  - `backend/app/models.py:200` `artifact_kind_from_session_type()`（可选：把 session_type 映射为大类 kind 用于展示）

### 3.2 新增响应 schema —— `backend/app/schemas.py`

参照 `backend/app/schemas.py:261` `SiteStatsResponse` 风格新增：

```python
class ModuleStatsItem(BaseModel):
    key: str
    session_type: str
    access_count: int
    session_count: int
    turn_count: int

class ModuleStatsOverview(BaseModel):
    modules: list[ModuleStatsItem]
    totals: dict[str, int]   # {"access_count":.., "session_count":.., "turn_count":..}
```

### 3.3 新增端点 —— 新建 `backend/app/routers/stats.py`

（新建而非塞进 `saved_artifacts.py`，职责更清晰；也可二选一。）

```python
router = APIRouter(prefix="/v1", tags=["stats"])

@router.post("/stats/module-access", status_code=201)
async def record_module_access(
    body: ModuleAccessRequest,
    user: GuipUserInfo = Depends(get_guip_user_info),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """前端点击进入模块时写入一条访问记录（埋点）。"""
    db.add(ModuleAccessLog(session_type=body.session_type, login_name=user.login_name))
    await db.commit()
    return {"ok": True}

@router.get("/stats/overview", response_model=ModuleStatsOverview)
async def stats_overview(
    request: Request,
    user: GuipUserInfo = Depends(get_guip_user_info),   # 见 §6 鉴权决策
    db: AsyncSession = Depends(get_db),
) -> ModuleStatsOverview:
    """分模块返回访问数 / 会话数 / 对话轮数。"""
    # 三个 group_by(session_type) 聚合后组装 modules + totals
    ...
```

- 复用依赖：`backend/app/deps.py` 的 `get_db`、`get_guip_user_info`。
- 聚合用 `sqlalchemy.select` + `func.count` / `func.sum` + `group_by`，与 `saved_artifacts.py:197` 的 `site_stats` 写法一致。

### 3.4 注册路由 —— `backend/app/main.py`

- 在 `backend/app/main.py:134` 附近（`from app.routers import ...`）增加：
  `from app.routers import health, sessions, ws, saved_artifacts, stats`
  并在 `app.include_router(...)` 区域加入 `app.include_router(stats.router)`。
- 若 §6 选择"免鉴权"，需把 `/v1/stats/overview` 加入 `backend/app/main.py:125` 的 `user_identity_middleware` 白名单（当前仅 `/healthz` `/readyz` `/metrics` 放行）。

---

## 4. 前端改动

### 4.1 埋点 —— `frontend/src/modules/home/HomePage.tsx`

- 当前进入模块的触发点：`frontend/src/modules/home/HomePage.tsx:55`
  `onEnter={() => navigate(agent.route)}`
- 改为先 fire-and-forget 上报再导航（**埋点失败不能阻塞用户进入模块**，需 `catch` 静默）：

```tsx
onEnter={() => {
  fetch('/v1/stats/module-access', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-User-Login-Name': loginName },
    body: JSON.stringify({ session_type: agent.sessionType }),
  }).catch(() => {});
  navigate(agent.route);
}}
```

- `agent.sessionType` 来自 `frontend/src/platform/registry.tsx`（已在 registry 中定义，见 §1），无需新增映射。
- `loginName` 由前端统一的 GUIP 用户态取得（与现有 `X-User-Login-Name` 头一致）。

> 备选埋点位置：也可在 `frontend/src/modules/workspace/ModuleWorkspacePage.tsx` 的 `useEffect` mount 时上报，优点是能覆盖"直接刷 URL / 深链进入"的场景；缺点是每次刷新都 +1，与"点击进入"语义略有差异。本方案默认采用 HomePage 点击上报。

---

## 5. 设计决策点（需确认）

请在实施前确认以下三项（括号内为建议默认值）：

1. **鉴权方式**：
   - A.（默认）沿用 `get_guip_user_info`，curl 调用需带 `-H "X-User-Login-Name: xxx"`；
   - B. 把 `/v1/stats/overview` 加入 `main.py:125` 白名单，公开可 curl（聚合数据暴露风险）。
2. **access_count 语义**：每次"点击进入模块"+1（含重复进入，符合"点击进入模块的次数"原话）。如要"独立访客数"则按 `login_name + session_type` 去重。
3. **端点归属**：默认**新建** `backend/app/routers/stats.py`；或并入已有 `saved_artifacts.py`。

---

## 6. 风险与兼容性

- 风险低：仅新增表 / 端点 / 前端埋点，不改任何现有逻辑与数据。
- 数据库：无迁移脚本（无 alembic），依赖 `Base.metadata.create_all` 自动建表；升级时注意首次启动会因新表而自动建表（幂等）。
- 前端兼容性：埋点为 `catch` 静默，接口异常不影响用户进入模块。
- CORS：`main.py:110` 已配置，新增 POST 端点复用现有 CORS（`X-User-Login-Name` 在 `allow_headers` 内）。

---

## 7. 测试与验收

> 遵循仓库规则：所有测试必须在**已有的 Docker 镜像**内执行，禁止宿主机直跑、禁止为测试重建基础镜像。

1. 在已有镜像内 `docker compose up` 启动后端（首次启动自动建 `module_access_log` 表）。
2. 用 curl 验证读取：
   ```bash
   curl -s -H "X-User-Login-Name: test" http://<host>/v1/stats/overview
   ```
   预期返回 `modules`（3 项）+ `totals`，初始 `access_count=0`。
3. 触发埋点后复测：
   ```bash
   curl -s -X POST -H "X-User-Login-Name: test" -H "Content-Type: application/json" \
        -d '{"session_type":"design-taste-frontend"}' http://<host>/v1/stats/module-access
   ```
   再次 `GET /v1/stats/overview` 应见 `ui.access_count` +1。
4. session / turn 计数：创建会话并发送多轮对话后，验证 `session_count` / `turn_count` 随 `Conversation` / `turn_count` 增长。

---

## 8. 涉及文件清单（一目了然）

**后端**
- `backend/app/models.py` —— 新增 `ModuleAccessLog` 模型（参照 `Conversation`/`ConversationTurn`）
- `backend/app/schemas.py` —— 新增 `ModuleStatsItem` / `ModuleStatsOverview` / `ModuleAccessRequest`
- `backend/app/routers/stats.py` —— **新建**：`POST /v1/stats/module-access` + `GET /v1/stats/overview`
- `backend/app/main.py` —— 挂载新 router（`:134` 区域）；免鉴权时改白名单（`:125`）
- `backend/app/deps.py` —— 复用 `get_db` / `get_guip_user_info`（不改）
- `backend/app/session/turn.py:280` —— `turn_count` 递增（已存在，仅作数据源，不改）
- `backend/app/routers/saved_artifacts.py:197` —— 现有 `site_stats`（参考写法，不改）

**前端**
- `frontend/src/modules/home/HomePage.tsx:55` —— 进入模块时埋点上报
- `frontend/src/platform/registry.tsx:17-19` —— 模块→session_type 映射（复用，不改）

**无需改动**
- 数据库迁移体系（无 alembic，依赖 `create_all`）
- WebSocket / 会话创建主流程（session、turn 数据源已就位）
