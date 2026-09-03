# 方案 v3：在现有分模块统计上扩展 ④user_count 与按日统计表

> **本文是增量方案**，基线与起点是已落地的提交
> `2ee1e004182fb5e2e47d7e4f20b30b5d7ae3a4f5`（feat：埋点 `POST /v1/stats/module-access` +
> 读取 `GET /v1/stats/overview`，含 access/session/turn 三项累计统计）。
>
> 本次**只新增两件事**：
> 1. **④ `user_count`** —— 统计有多少用户使用平台；
> 2. **按日统计表 `module_stats_daily`** —— 按日期存储四项计数，支持 `?days=n` 查询最近 n 日
>    （返回体**先总数、后逐日详情**）。
>
> 除必要扩展外，**不改动现有接口行为**。
>
> 文档日期：2026-09-01

---

## 0. 现有实现基线（务必以此为准）

### 0.1 已落地文件（来自 commit `2ee1e00`）

| 文件 | 内容 |
| --- | --- |
| `backend/app/models.py`（末部 +36 行） | `ModuleAccessLog` 模型：`id`（`BigInteger().with_variant(Integer,"sqlite")` 自增主键）、`session_type`（`String(32)`）、`login_name`（`String(128)`）、`created_at`（`DateTime(timezone=True)`，`server_default=now()`）；`__table_args__` 联合索引 `ix_module_access_log_session_created`（`session_type`, `created_at`） |
| `backend/app/main.py` | ① 在 `create_all` 之后新增**显式幂等 DDL 迁移**（`CREATE TABLE IF NOT EXISTS module_access_log` + `CREATE INDEX IF NOT EXISTS ...`，BIGSERIAL/PG 语法，try/except 仅告警）；② 导入并挂载 `stats.router` |
| `backend/app/schemas.py`（+37 行） | `ModuleAccessRequest`（`session_type: SessionType` + 白名单校验）、`ModuleStatsItem`（`key`/`session_type`/`access_count`/`session_count`/`turn_count`）、`ModuleStatsOverview`（`modules: list[ModuleStatsItem]` + `totals: dict[str, int]`） |
| `backend/app/routers/stats.py`（新增 104 行） | `_MODULE_KEYS`（枚举值→`ui`/`drawio`/`video`）；`POST /v1/stats/module-access`（201）；`GET /v1/stats/overview`（三条 `group_by(session_type)` 聚合 + 固定三模块输出 + `totals`） |
| `frontend/src/types/api.ts`（+20 行） | `ModuleStatsItem` / `ModuleStatsOverview` 类型 |
| `frontend/src/api/stats.ts`（新增 17 行） | `recordModuleAccess(sessionType)`、`getModuleStatsOverview()`，复用 `api` 客户端（自动注入身份头、`API_BASE_PATH=/design_agent`） |
| `frontend/src/modules/workspace/ModuleWorkspacePage.tsx`（+9 行） | `useEffect` 依赖 `agent?.sessionType`，挂载即上报一次，`.catch(() => {})` 静默 |
| `backend/tests/conftest.py`（新增 45 行） | 内存 SQLite（aiosqlite + StaticPool）+ `Base.metadata.create_all`；覆盖 `get_db`；`httpx.ASGITransport`（**不触发 lifespan**） |
| `backend/tests/test_module_stats.py`（新增 153 行） | 8 个用例，见 §0.3 |
| `README.md`（+49 行） | `## 分模块使用统计（埋点与查询）` 章节 |
| `openspec/changes/add-module-usage-stats/` | OpenSpec change（proposal/design/tasks/spec），**tasks 全部 `[x]` 已完成，但尚未 sync 到 `openspec/specs/`，也未归档** |

### 0.2 现有统计口径（`routers/stats.py:1-10`、`README.md:162-205`）

| 指标 | 口径 | 数据源 |
| --- | --- | --- |
| `access_count` | 每次进入模块 +1，**累计**，不按用户去重 | `module_access_log` 行数 |
| `session_count` | 累计创建的 Session 数，**不过滤 `deleted`** | `COUNT(conversations.id)` |
| `turn_count` | 累计对话轮数，**不过滤 `deleted`** | `SUM(conversations.turn_count)` |

- 固定输出三模块（`ui` / `drawio` / `video`），0 值也返回；`totals` 为三模块求和。
- 鉴权沿用 `get_guip_user_info`（`X-User-Login-Name` 缺失 → 401）。
- 埋点 `session_type` 仅接受三个枚举值，非法 → 422。

### 0.3 现有测试约定（影响新表实现方式）

- 测试**不跑 lifespan**，因此 `main.py` 的显式 DDL 迁移在测试中**不会执行**；
  表由 `conftest.py` 的 `Base.metadata.create_all` 建立。
- ⇒ **新表 `module_stats_daily` 必须是一个继承 `Base` 的正规 SQLAlchemy 模型**（否则测试无表），
  **同时**沿用现有约定在 `main.py` 加显式幂等 DDL（生产 PG 用）。
- ⇒ 主键自增类型须沿用 `BigInteger().with_variant(Integer, "sqlite")` 以兼容 SQLite。

### 0.4 与旧草案的差异（旧版 `docs/stats-overview-plan.md` 已作废的部分）

| 项 | 旧草案（错误/已过时） | 实际实现（以实码为准） |
| --- | --- | --- |
| 埋点位置 | `HomePage.tsx:55` 的 `onEnter` 点击 | `ModuleWorkspacePage.tsx` **组件挂载**时（依赖 `agent?.sessionType`） |
| 建表方式 | 依赖 `create_all` 隐式建表 | **显式幂等 DDL 迁移**（`main.py`），不依赖 `create_all` |
| `deleted` 过滤 | 聚合时 `where(deleted == False)` | **不过滤 `deleted`**（软删除不扣除） |
| `turn_count` 累计 | — | `SUM(conversations.turn_count)`（非 `conversation_turns` 行数） |
| 端点 | 仅 `/v1/stats/overview` | `/v1/stats/module-access` + `/v1/stats/overview`（均已上线） |

---

## 1. 本次新增范围（仅两项）

### 1.1 ④ `user_count` —— 使用平台的用户数

**结论：`user_count` 是派生指标（去重计数），不是事件计数器。**

- 口径：`COUNT(DISTINCT login_name)`（去重用户数），非事件次数。
- **数据源已存在，通常无需新增埋点端点**：
  - `module_access_log.login_name` —— 现有埋点每次进入模块都已写入登录名；
  - `conversations.login_name` —— 会话创建时已记录归属用户。
- ⚠️ **不可加性（最重要）**：`user_count` **不能**由每日值求和。
  同一用户连续 3 天活跃 → 每天各 1，但区间总数仍是 **1**（按日求和会错算成 3）。
  ⇒ 区间 `user_count` 必须在整个窗口内**重新 `COUNT(DISTINCT)`**；
  而 `access_count` / `session_count` / `turn_count` 可安全按日求和。

**待确认的口径边界（决策点 ①）**：

- 口径 A（推荐，零新增端点）：**使用平台 = 使用过任一模块**（有过模块访问 或 有过会话）。
  纯派生，直接对 `module_access_log.login_name ∪ conversations.login_name` 去重。
- 口径 B：**使用平台 = 打开过平台**（含只逛首页 / 个人空间、未进入任何模块）。
  此口径下必须**新增一个平台级埋点端点**（如 `POST /v1/stats/platform-access`，
  在应用外壳挂载时上报一次），否则无法统计"只看不点"的用户。

### 1.2 `module_stats_daily` —— 按日统计表

按 `日期 × 模块` 存储四项计数，并额外存一行**平台汇总行**（跨模块去重后的 `user_count`）。

```python
class ModuleStatsDaily(Base):
    """按日分模块统计快照（module-access / session / turn / user）。

    建表沿用现有约定：模型注册进 Base（供测试 create_all），
    生产由 main.py 的显式幂等 DDL 迁移负责（项目无 Alembic）。
    """
    __tablename__ = "module_stats_daily"
    __table_args__ = (
        UniqueConstraint("stat_date", "session_type", name="uq_module_stats_daily_date_type"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    stat_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    # 三个模块枚举值之一，或平台汇总哨兵值 "__platform__"
    session_type: Mapped[str] = mapped_column(String(32), nullable=False)
    access_count:  Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    session_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    turn_count:    Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    user_count:    Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
```

- **唯一约束 `(stat_date, session_type)`** 保证刷新**幂等**（可安全重算 / 回填历史）。
- 每天 4 行：3 个模块行 + 1 个 `session_type='__platform__'` 汇总行。
  汇总行的 `access/session/turn` = 三模块之和；`user_count` = **当日跨模块去重**后的用户数
  （单独算，不等于三模块之和）。

### 1.3 按日口径定义

| 指标 | 按日计算方式 |
| --- | --- |
| `access_count` | `COUNT(module_access_log)` where `date(created_at)=D` and `session_type=S` |
| `session_count` | `COUNT(conversations)` where `date(created_at)=D` and `session_type=S`（**不过滤 `deleted`**，与现有累计口径一致） |
| `turn_count` | `COUNT(conversation_turns)` JOIN `conversations`，按 **`conversation_turns.started_at`** 归日（**不过滤 `deleted`**） |
| `user_count` | `COUNT(DISTINCT login_name)`：当日该模块 `module_access_log.login_name` ∪ 当日有轮次的会话的 `login_name` |

⚠️ **按日 `turn_count` 不能用 `SUM(conversations.turn_count)`**：该字段是每会话的**累计值**，
无法归到某一天。必须数 `conversation_turns` 行（`started_at`）。详见 §3 的口径一致性风险。

---

## 2. 接口设计

### 2.1 扩展现有 `GET /v1/stats/overview`（加 `user_count`，保持向后兼容）

在现有三项基础上**增加 `user_count`**（模块级 + `totals`），其余结构不变：

```json
{
  "modules": [
    { "key": "ui", "session_type": "design-taste-frontend",
      "access_count": 50, "session_count": 20, "turn_count": 130, "user_count": 8 }
  ],
  "totals": { "access_count": 100, "session_count": 40, "turn_count": 250, "user_count": 12 }
}
```

- `user_count` = **全量累计去重用户数**（不分时间窗），与其余三项的"累计"口径对齐。
- ⚠️ 变更影响：现有测试 `test_module_stats.py` 中
  `data["totals"] == {"access_count": .., "session_count": .., "turn_count": ..}` 的**全等断言会失败**
  （`test_overview_initial_zero:64`、`test_soft_deleted_not_deducted:117`、`test_modules_isolated:134`），需同步更新。

### 2.2 新增 `GET /v1/stats/daily?days=n`（推荐新增独立端点）

> **为什么不直接给 `/v1/stats/overview` 加 `days` 参数？**
> `/overview` 是"全量累计"语义，若加 `days` 会让它变成"窗口累计"，语义与响应结构都会随参数漂移，
> 且破坏现有前端调用。故**推荐新增独立端点**，两者语义隔离（决策点 ②）。

```bash
curl -s -H "X-User-Login-Name: <login>" \
  "http://localhost:8848/design_agent/v1/stats/daily?days=7"
```

响应（**先总数，后逐日详情**）：

```json
{
  "range": { "days": 7, "start_date": "2026-08-26", "end_date": "2026-09-01" },

  "totals": {
    "access_count": 100, "session_count": 40, "turn_count": 250,
    "user_count": 12,
    "by_module": [
      { "key": "ui",     "session_type": "design-taste-frontend", "access_count": 50, "session_count": 20, "turn_count": 130, "user_count": 8 },
      { "key": "drawio", "session_type": "drawio-skill",          "access_count": 30, "session_count": 12, "turn_count": 75,  "user_count": 5 },
      { "key": "video",  "session_type": "hyperframes",           "access_count": 20, "session_count": 8,  "turn_count": 45,  "user_count": 4 }
    ]
  },

  "daily": [
    {
      "date": "2026-08-26",
      "totals":    { "access_count": 10, "session_count": 4, "turn_count": 25, "user_count": 3 },
      "by_module": [
        { "key": "ui", "session_type": "design-taste-frontend", "access_count": 5, "session_count": 2, "turn_count": 12, "user_count": 2 },
        { "key": "drawio", "session_type": "drawio-skill", "access_count": 3, "session_count": 1, "turn_count": 8, "user_count": 1 },
        { "key": "video", "session_type": "hyperframes", "access_count": 2, "session_count": 1, "turn_count": 5, "user_count": 1 }
      ]
    }
    // … 共 n 天
  ]
}
```

聚合规则（务必按此实现）：

| 位置 | access / session / turn | `user_count` |
| --- | --- | --- |
| `totals`（区间） | 窗口内按模块 **SUM**（可加） | 窗口内 `COUNT(DISTINCT login_name)`（**不可加，须重算**） |
| `totals.by_module` | 按模块 SUM | 按模块 `COUNT(DISTINCT)` |
| `daily[].totals` | 当天三模块之和 | 读数表中 `__platform__` 行的 `user_count` |
| `daily[].by_module` | 直读表中模块行 | 直读表中模块行 |

- `days` 默认 `7`，建议 clamp `1..365`。
- 范围内缺行（未刷新 / 无数据）在 `daily` 中**补 0**，不缺天。

### 2.3 新增 `POST /v1/stats/daily/refresh`（刷新 / 回填）

```bash
curl -s -X POST -H "X-User-Login-Name: <login>" \
  "http://localhost:8848/design_agent/v1/stats/daily/refresh?days=1"
```

- 参数：`date=YYYY-MM-DD` 或 `days=N`（均不给则刷新今天）。
- 行为：按 §1.3 口径聚合 → `INSERT ... ON CONFLICT (stat_date, session_type) DO UPDATE`（幂等）。
- 用途：① 定时刷新当天；② **历史回填**（如 `days=365` 补齐上线至今的每日数据）。
- 鉴权：写接口，**必须**沿用 `get_guip_user_info`。

---

## 3. 口径一致性风险（需重点关注）

### 3.1 `turn_count` 两套算法可能不完全相等

- 现有**累计**口径：`SUM(conversations.turn_count)`（`routers/stats.py:76`）；
- 本次**按日**口径：`COUNT(conversation_turns)` 按 `started_at`。
- 二者并非严格互推：被中断 / 崩溃的轮次可能出现"`turn_count` 已自增但 `conversation_turns` 未落行"
  （或反之），导致"按日求和 ≠ 累计值"。
- **建议**：实现后用同一数据集做一次对账（`SUM(daily.turn_count)` vs `overview.turn_count`），
  若偏差不可接受，再决定是否把累计口径也改为 `COUNT(conversation_turns)`（**属行为变更，需单独批准**）。

### 3.2 日期分桶的时区与跨库兼容性

- `created_at` / `started_at` 均为 `DateTime(timezone=True)`（PG `TIMESTAMPTZ`）。
- 测试用 SQLite，不支持 PG 的 `AT TIME ZONE`；SQLite 的 `DATE()` 也不带时区语义。
- ⇒ **推荐做法（跨库通用）**：在 **Python 侧**计算当天 `[start, end)` 的 datetime 边界，
  用 `created_at >= start AND created_at < end` 做范围过滤，
  **不使用任何数据库特有的日期函数**。这样 PG 与 SQLite（测试）行为一致、可单测。
- 时区需统一（建议 `Asia/Shanghai`，决策点 ④）。

### 3.3 `user_count` 不可加

已在 §1.1 强调。实现时**切勿**对日值求和得到区间值；`__platform__` 行的 `user_count`
也只代表"当天"，不能跨天相加。

---

## 4. 实施步骤（改动清单）

| # | 文件 | 改动 |
| --- | --- | --- |
| 1 | `backend/app/models.py` | 新增 `ModuleStatsDaily` 模型（§1.2）；主键沿用 `BigInteger().with_variant(Integer,"sqlite")`；`session_type` 用 `String(32)`（与 `ModuleAccessLog` 一致，**不用 Enum**，因需存 `__platform__` 哨兵值） |
| 2 | `backend/app/main.py` | 在现有 `module_access_log` 显式 DDL 之后，追加 `module_stats_daily` 的幂等 DDL（`CREATE TABLE IF NOT EXISTS` + 唯一约束索引），同一 try/except 告警风格 |
| 3 | `backend/app/schemas.py` | `ModuleStatsItem` 增加 `user_count: int`；新增 `DailyStatsItem`、`StatsDailyResponse`（`range` / `totals` / `daily`） |
| 4 | `backend/app/routers/stats.py` | ① `stats_overview` 增加 `user_count` 聚合（累计去重）与 `totals`；② 新增 `GET /v1/stats/daily`；③ 新增 `POST /v1/stats/daily/refresh` |
| 5 | 新建 `backend/app/stats/aggregator.py`（建议） | 抽出"按天聚合 + upsert + 窗口去重"逻辑（Python 侧算日期边界，跨 PG/SQLite 通用），便于单测、避免 router 臃肿 |
| 6 | `backend/tests/test_module_stats.py` | 更新 `totals` 全等断言（新增 `user_count`）；新增用例：日表刷新幂等、窗口 `user_count` 去重（同用户多天仍为 1）、缺日补 0、`days` 越界 |
| 7 | `README.md` | `## 分模块使用统计` 章节补充 `user_count` 口径与 `/v1/stats/daily?days=n`、`/v1/stats/daily/refresh` 用法 |
| 8 | `openspec/` | 见 §6 |

前端：**本次无需改动**（埋点已覆盖 `login_name`，`user_count` 走后端派生）。
仅当决策点 ① 选口径 B 时，才需在应用外壳新增平台级埋点。

---

## 5. 测试与验收

> 遵循仓库规则：所有测试必须在**已有的 Docker 镜像**内执行，禁止宿主机直跑、禁止为测试重建基础镜像。

1. 后端单测（容器内 `cd backend && pytest`）：
   - 现有 8 个用例仍通过（需同步更新 `totals` 断言）；
   - 新增：`user_count` 去重正确、**同用户多天活跃 → 窗口 `user_count` 为 1（非 n）**、
     `refresh` 幂等（重复调用不翻倍）、缺日补 0、`days` clamp。
2. 容器内 curl 全链路验收：
   ```bash
   # 1) 埋点（模拟进入模块）
   curl -s -X POST -H "X-User-Login-Name: alice" -H "Content-Type: application/json" \
        -d '{"session_type":"design-taste-frontend"}' \
        http://localhost:8848/design_agent/v1/stats/module-access

   # 2) 刷新今天入日表
   curl -s -X POST -H "X-User-Login-Name: alice" \
        "http://localhost:8848/design_agent/v1/stats/daily/refresh?days=1"

   # 3) 查最近 7 天：先 totals、后 daily
   curl -s -H "X-User-Login-Name: alice" \
        "http://localhost:8848/design_agent/v1/stats/daily?days=7"

   # 4) 累计视图（含新增 user_count）
   curl -s -H "X-User-Login-Name: alice" \
        http://localhost:8848/design_agent/v1/stats/overview
   ```
3. 对账：`SUM(daily[*].turn_count)` 与 `overview.turn_count` 的偏差（见 §3.1）。
4. 前端 `npm run lint` + `npm run build` 通过（前端无改动，回归验证）。

---

## 6. OpenSpec 工作流

- 现状：`openspec/changes/add-module-usage-stats/` **tasks 全部完成但既未 sync 也未归档**；
  `openspec/specs/` 下只有 `hyperframes-backend-alignment`、`qwen-voice-passthrough`。
- 本次新增建议（决策点 ⑤）：
  - **方案 A（推荐）**：新建 change `add-module-usage-daily-stats`
    （proposal / design / tasks / `specs/module-usage-daily-stats/spec.md`），
    沿用现有 change 的目录与写法；实施完成后再做 sync + archive。
  - **方案 B**：直接扩展现有 `add-module-usage-stats`（在其 proposal/spec/tasks 中追加），
    最后一次性 sync + archive。
- ⚠️ 按既有教训（见长期记忆）：**归档前必须先评估 delta spec 同步**，
  顺序为 **sync（或用户确认跳过）→ 再归档**，避免归档后 `openspec/specs/` 为空。

---

## 7. 决策点（实施前需确认）

1. **`user_count` 口径**：A（使用过任一模块，**零新增端点**，推荐）/ B（打开过平台即算，需新增平台级埋点端点）。
2. **窗口查询端点**：A（新增 `GET /v1/stats/daily?days=n`，推荐，保持 `/overview` 语义不变）/
   B（给 `/v1/stats/overview` 加 `days` 参数，响应随参数变形）。
3. **是否给现有 `/overview` 加 `user_count`**：是（需同步改 3 处测试断言）/ 否（只在新端点出现）。
4. **日期分桶时区**：`Asia/Shanghai`（推荐）/ UTC / 由配置指定。
5. **OpenSpec**：新建 change（推荐）/ 扩展现有 change。
6. **当日实时性**：`refresh` 由外部 cron 触发即可 / 在 `main.py` lifespan 加后台定时任务每小时刷新当天。
7. **`days` 默认值与上限**：默认 7、上限 365（推荐）/ 其他。
8. **`daily` 排序**：日期升序（推荐）/ 降序。

---

## 8. 涉及文件清单（本次改动）

**后端（改）**
- `backend/app/models.py` —— 新增 `ModuleStatsDaily`（参照现有 `ModuleAccessLog` 写法与 sqlite variant 约定）
- `backend/app/main.py` —— 在现有 `module_access_log` 幂等 DDL 之后追加 `module_stats_daily` 的 DDL
- `backend/app/schemas.py` —— `ModuleStatsItem` 加 `user_count`；新增 `DailyStatsItem` / `StatsDailyResponse`
- `backend/app/routers/stats.py` —— `stats_overview` 加 `user_count`；新增 `daily` 与 `daily/refresh` 端点
  （`_MODULE_KEYS` 复用现有映射）
- `backend/tests/test_module_stats.py` —— 更新 `totals` 断言 + 新增日表用例

**后端（新建）**
- `backend/app/stats/aggregator.py` —— 按天聚合 / upsert / 窗口去重（建议）

**前端**
- **本次无需改动**（埋点已记录 `login_name`；仅当决策点 ① 选 B 时才需新增平台级埋点）

**文档 / 流程**
- `README.md` —— `## 分模块使用统计` 章节补充 `user_count` 与日表接口
- `openspec/changes/<new-change>/` —— proposal / design / tasks / specs（见 §6）
- `docs/stats-overview-plan.md` —— 本文档

**不改动**
- 现有 `POST /v1/stats/module-access` 埋点契约（请求体 / 422 / 401 行为保持）
- 现有累计口径（`session_count` / `turn_count` **不过滤 `deleted`** 的行为保持）
- `conftest.py` 的测试基建（新表经 `Base.metadata.create_all` 自动进入测试库）
- 现有 `GET /v1/stats/all`（`saved_artifacts.py:197` 的作品/收藏统计，完全独立）
