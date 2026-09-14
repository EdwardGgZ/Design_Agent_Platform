# 后端代码审查报告 v2（2026-09-03 复审）

> 状态：**只读分析，未修改任何代码**。
> 本文件**取代 v1**（`BACKEND_CODE_REVIEW_2026-09-02.md`）作为行动依据；v1 保留作历史记录。
> **条目的落地状态以代码为准**：本文件是审查时点的快照，其中多条问题已在后续提交中修复（drawio 产物键、准入上限与池容量联动、`/deactivate` 归档失败上报与「先停进程后归档」、`tar` 安全解压、需求文档同步持锁、会话/用户标识与存储键校验、`/stats/all` 管理员门槛、收藏并发与转存回滚、连接池自愈等）。阅读时请对照当前 HEAD 复核，不要据本文直接判定问题仍存在。
> 复审原因：v1 之后合入三个后端重构提交，数据层、统计、产物/收藏三块被大幅改写。
> 方法：主代理核验 + 3 个 code-explorer 子代理分块复审（数据层与装配、统计与埋点、产物与收藏），关键结论均回读当前 HEAD 源码逐条取证。

## 复审基线与覆盖范围

**审查基线 = 当前 HEAD `9113da5`**（工作区干净），覆盖 `bf2ea7f` 及之后的全部提交。

分支拓扑说明（这解释了 v1 为何会漏判）：v1 撰写时所在分支**尚未合入 main 侧并行开发的 `66b0182`**，直到 `bf2ea7f`（Merge branch 'wmd' into main）两条线才统一。因此 v1 的产品/收藏相关结论（即 1.3）是基于旧代码得出的，属"信息不足导致的过期结论"，已在本文修正。

`bf2ea7f..HEAD` 的后端完整变更集（23 个文件，已全部复审）：

| 提交 | 主题 | 触及 |
|---|---|---|
| `3cc37d4` | 模块访问埋点改按日聚合，拆分活跃量/实际量用户口径 | main / models / stats-router / schemas / aggregator / **新增 recorder.py** / conftest / test_module_stats |
| `836ffc6` | 数据库层收敛为 `app/db` 包，业务与测试**全面移除 SQLite** | `app/db.py` → `app/db/`（engine / init / models）/ deps / main / health / ws / pyproject / conftest |

另需纳入视野的是 **`66b0182`（产物与收藏并入轮次行，新增收藏独立桶/API，中断恢复上下文增强）**——它虽在 `bf2ea7f` 之前提交（main 侧），但对 v1 不可见，其改动（config / artifacts / models / plugins-base / saved_artifacts / sessions / schemas / live_session / recovery_context / supervisor / turn / storage-s3）已包含在当前基线中并完成复审。

**覆盖验证**：`git diff --stat a80c219 HEAD -- backend/app backend/tests` 共 25 个文件、+1436/-661，与上文完全一致，无遗漏。

**确实未被改动、v1 条目原样沿用**（已用 `git diff a80c219 HEAD` 证实为零变更，并重新 grep 定位行号）：`pool/*`、`runtime/*`、`store/session.py`、`session/session_log.py`、`plugins/registry.py`、`plugins/*/archiver.py`、`core/adapter.py`、`observability/*`（唯一例外：`plugins/base.py` 1 行）。

---

## 一、v1 三个实证 bug：复核结论

| # | 问题 | 结论 | 当前证据 |
|---|---|---|---|
| 1.1 | drawio 产物映射键不匹配 | **仍然存在（半修）** | `core/artifacts.py:34-37` 中 `design-taste-frontend` 已修对，但 `"drawio"` 仍是旧键；调用方 `session/supervisor.py:939` 与 `pool/agent.py:965` 均传 `SessionType.DRAWIO_SKILL.value == "drawio-skill"` → miss → 回退 `("mp4",)`（`artifacts.py:47`）→ **drawio 产物 100% 无预览/下载/收藏** |
| 1.2 | `str(Enum)` 查表恒 `"other"` | **仍然存在** | `db/models.py:210-217` 仍是 `mapping.get(str(session_type), "other")`；镜像 Python 3.11（`Dockerfile:8`）下 `str(枚举成员)` → `"SessionType.DRAWIO_SKILL"`。同类用法在 `routers/saved_artifacts.py:385,392`；而同文件 `:427-431` 已用 `hasattr(..., "value")` 绕过 —— 写法自相矛盾，反证未修 |
| 1.3 | 收藏深拷贝无读取入口 / 被 CASCADE 误删 | **已修复** | 新增读取端点 `GET /v1/sessions/{sid}/turns/{turn_index}/artifact/saved`（`saved_artifacts.py:169-192`，支持 Range/source/stream，已注册于 `main.py:164`）；`SavedArtifact` 表与 `artifact_id` FK 已随重构消失，DB 级 CASCADE 只存在于 `ConversationTurn.conversation_id`（`models.py:162-164`），软删不触发；裁剪（`supervisor.py:1014-1024`）与软删（`sessions.py:404-418`）只清会话桶、不动收藏桶副本 |

**1.3 的残留（新增 P1）**：裁剪/软删把 `artifacts` 置 `None` 后，收藏条目的 `title` / `filename` / `file_size_bytes` 全部丢失 → 下载退化为 `{sid}_{idx}.bin`，`_artifact_content_type` 回退 `video/mp4`（`sessions.py:116`）→ **收藏的 html/svg 预览失败**。建议收藏时把 filename / size / content-type 快照进 `saved_*` 列。

---

## 二、v1 条目复核：已修复

| 原条目 | 结论 | 证据 |
|---|---|---|
| `module_access_log` 表结构在 `main.py` DDL 与 ORM 模型中双份定义 | **已修复** | 全仓已无 `module_access_log`；单一真源为 `db/models.py` + `db/init.py:31-32` 的 `create_all`；`main.py:23-28` 只剩一次 `init_db()` 调用，无 DDL |
| 测试依赖 aiosqlite、不跑 lifespan，导致新表需同时满足两条建表路径 | **已修复**（衍生新问题见 3.3/3.4） | `tests/conftest.py:16` 改用 asyncpg，backend 已无 sqlite；建表只走 `Base.metadata`（`conftest.py:72-73`） |

---

## 三、v1 条目复核：仍然存在（行号已更新）

### 3.1 数据层与装配

- **`db/engine.py:19-20` 连接池零配置**：仍只有 `create_async_engine(settings.db_url)`，无 `pool_size` / `max_overflow` / `pool_pre_ping` / `pool_recycle`。asyncpg 默认 5+10（池上限 15）与 `max_live_sessions=16` 不匹配；LB/防火墙切断空闲长连接后首请求报 `InterfaceError`。
- **`main.py:18` 日志初始化晚于插件挂载**：`configure_logging()` 在 lifespan 内，而 `main.py:159-180` 的插件导入与 `logger.info`（`:172`）在模块导入期执行 → 走 `logging.lastResort`（WARNING 级），**最需要可观测的启动阶段 INFO 全丢**。
- **`config.py:40` `db_url` 默认值与部署不一致**：默认 `postgresql+asyncpg://localhost:5432/oh`（无账密、库名 `oh`），而 compose 是 `POSTGRES_DB=dap` / 用户 `dap`；漏配时静默连到本地错误库，且无前缀校验。

### 3.2 统计模块

- **`/overview` 的 N+1 未修复，反而从 8 条恶化到 10 条**：`routers/stats.py:127-128`（循环内 3×2=6）+ `:137-138`（2）+ `:89-96`/`:101-109`（2）；底层仍是"每模块一条 SELECT + Python `set()` 去重"（`aggregator.py:84-94, 97-106`）。
- **`days=1000` 全量入内存未修复**：`stats.py:158` 仅 clamp；`aggregator.py:171-195` 两路 `.all()` 无 LIMIT/分页，`:197-202` 预建 1000×4 个桶。（改善点：点击侧改读新的 `module_access_daily`，不再扫逐次点击。）
- **时区口径不一致未修复**：统计侧 `aggregator.py:39`（UTC+8），日配额侧 `routers/sessions.py:309-311` 仍 `datetime.now(timezone.utc).date()` → 同一天两个日界，差 8 小时。
- ✅ `user_count` 不可加、**整窗去重**的口径**已保持**（`aggregator.py:239-245`、输出 `:253`；测试 `test_module_stats.py:365-384`），且语义被拆分为 active / actual 后更清晰。

### 3.3 池与运行时（源码未动，仅行号漂移）

| 条目 | 当前位置 |
|---|---|
| 容量不联动：`max_live_sessions=16`（`config.py:74`）vs `warm_pool_size=3`（`config.py:147`） | 矛盾依旧，准入按 16 放槽、池只有 3 个容器 |
| `WarmPool.acquire` 失败直接置回 IDLE（`release` 失败路径则会重建容器） | `pool/manager.py` 未改动 |
| `deactivate` 先归档再 `_stop_oh()`，随后 rmtree 删未落盘快照 | `pool/agent.py:845-850` 未改动 |
| `/deactivate` 吞异常后仍返回成功 → 会话静默丢失 | `pool/agent.py:515-577` + `:845-865` 未改动 |
| `/requirement-docs/sync` 不持锁、`session_id` 在 `await req.body()` 之后才读 | `pool/agent.py:895-915` 未改动 |
| `tarfile.extractall` 无 `filter=` → Zip-Slip | **4 处**：`pool/agent.py:676`、`plugins/frontend/archiver.py:55`、`drawio/archiver.py:52`、`hyperframes/archiver.py:59` |
| `session_id`/`tenant_id` 未校验即拼路径；控制端口无鉴权且发布到宿主机 | `pool/agent.py:785`、`:346`、`manager.py:393-394` 未改动 |
| `storage/local.py` 的 key 零校验 + `X-Arti-Filename` 未取 basename | `storage/local.py`、`session/supervisor.py:1056` 未改动 |
| `orphan_scan` 死代码（全仓无调用点） | `session/supervisor.py:1369` |
| `except ConnectionError` 在 container 模式下不生效（该模式抛 `BackendProcessError`） | `session/turn.py:679` |
| `_emit_backend_failed` 只打点、不发错误帧 | `routers/ws.py:61`（调用点 `:258,287,340,349`） |
| `TurnHandler` 类体多一级缩进（E117） | `session/turn.py:56-1051` 全部方法仍为 8 空格 |
| `asyncio.get_event_loop().time()` | `pool/manager.py:418,419,473,488,551` |
| `pump_ready` 用 900s 做就绪 deadline | `session/turn.py` |

---

## 四、v2 新增问题

### P0 — 正确性与安全

1. **`db/init.py:31-44` 建表与建索引是两个独立事务，无并发互斥** → 多副本同时启动（或与首个请求并发）时 `checkfirst` 与 `CREATE` 之间存在竞态，可抛 `duplicate_table` / `duplicate_object`（Enum 的 `CREATE TYPE`）；异常被 `main.py:27-28` 整段吞掉 → 服务"带病启动"，表/索引缺失直到业务请求才 500。建议合并为单个 `engine.begin()`，首句 `SELECT pg_advisory_xact_lock(<固定值>)`。
2. **`main.py:27-28 / 39-40 / 59-60` 初始化失败只 `logger.warning("...%s", exc)`，无 `exc_info`** → 建表/索引失败、MinIO 预热失败、启动收敛失败均不可观测，`/readyz`（`routers/health.py:93`）仍报 ok。建议带 `exc_info=True`，并把 `init_db` 失败写入 `/readyz` 降级条件。
3. **新增两张写时聚合表，与"无快照表"架构决策冲突**（`stats/recorder.py:76-92` + `db/models.py:220-283`：`module_access_daily` / `module_access_user_mark`）→ 而 `stats.py:17-20`、`aggregator.py:5-6,147-148` 的注释仍宣称"无快照、永远实时" → 口径自相矛盾；聚合一旦写错**无原始明细可订正/重放**。建议：注释改为"会话侧实时、点击侧写时聚合"，或保留可定期清理的原始明细。
4. **旧点击表未迁移也未 DROP**（`db/init.py` 全仓已无 `ModuleAccessLog`、无迁移代码）→ 上线后 **`access_count` 归零重算** + 残留孤儿表。建议加一次性幂等迁移 `INSERT INTO module_access_daily SELECT ... GROUP BY` 再删旧表。
5. **`routers/saved_artifacts.py:276-291` `/v1/stats/all` 越权** → 仅凭登录头即可读全站 `login_name` + 作品/收藏数（docstring 自称"管理员视角"），无任何管理员校验。建议加管理员白名单或开关。
6. **`saved_artifacts.py:126` 存储键拼接未清洗** → `dst_key` 直接拼 `art["filename"]`（可含 `../`、路径分隔符）→ 存储键越界。建议 `Path(name).name` 清洗。

### P1 — 性能与可靠性

7. **`stats/recorder.py:53-93` 每次点击 4 次 DB 往返**（条件 UPDATE / INSERT / INSERT / UPDATE + commit）。建议 daily 两步合并为 `INSERT ... ON CONFLICT DO UPDATE SET access_count = module_access_daily.access_count + 1, active_user_count = ... + excluded.active_user_count`。
8. **`stats/recorder.py:31-93` 无异常兜底** → DB 抖动即 500（前端已 catch 不阻塞导航，但污染 5xx 指标）。建议 `try/except` + 告警日志，仍返回 201。
9. **`stats/recorder.py:58,63-73` `last_counted_day < day` 一旦写入未来日期**（参数误用 / 时钟回拨）则永假，该用户**永久漏计**活跃量（行不删除）。建议 `day` 加 `day <= today_in_tz()` 断言。
10. **`aggregator.py:91-94,103-106` `SELECT DISTINCT login_name` 拉全表到 Python 去重**，且 `login_name != ""` 非 sargable → conversations 全表扫描 ×4（overview 调 4 次）。建议改 `COUNT(DISTINCT login_name)` 分组一次出三模块+平台值。
11. **同步阻塞 I/O 仍在 async 路径**：`saved_artifacts.py:132,135`（`boto3.copy_object` / `shutil.copy2` 整文件复制）、`supervisor.py:958`（`storage.save`）、`supervisor.py:1019`（`storage.delete`）→ 大 mp4 复制/上传期间阻塞全局事件循环。统一 `run_in_threadpool` / `asyncio.to_thread`。
12. **产物整份入内存**：`supervisor.py:1058` `await resp.read()`、`pool/agent.py:972` `read_bytes()` + `total=60` 超时 → 大视频 OOM 或超时丢产物。改流式落盘 + 按大小分档超时。
13. **测试库并发冲突**：`tests/conftest.py:68-77` 每用例在**共享** `dap_test` 库上 `drop_all` + `create_all` → 两个测试会话（本地+CI 或 pytest-xdist）并发即互相清库、随机失败；`drop_all` 遇其他连接持锁会挂住。建议库名附加 `os.getpid()` 后缀或改用事务回滚隔离。
14. **测试强制依赖外部 PostgreSQL**（`conftest.py:28-36,50-57`，连接信息全取 `DB_URL`）→ 宿主机直跑必失败，只能在本仓 compose 环境内复现；该约束未在 `pyproject.toml` / README 声明。建议补 CI 运行说明 + "连不上则 `pytest.skip` 并提示进容器"的守卫。
15. **`db/init.py:39-42` 与 `db/models.py:100,158` 索引名双份硬编码** → 改模型索引名时 `init.py` 不会跟着变，且残留旧索引（v1 中"表结构双份定义"已修，但索引以另一种形态残留）。建议从 `Base.metadata.tables[...].indexes` 生成 DDL。
16. **收藏"先查后写"无锁**（`saved_artifacts.py:97-141`）→ 并发收藏可绕过 50 上限并重复 copy。建议 `SELECT ... FOR UPDATE` 或条件 UPDATE 占位。

### P2 — 工程质量

17. **`schemas.py:344-345` vs `:374-377` `active_user_count` 同名不同义** → overview 里是"累计去重人数"、daily 里是"人天（可加）"；daily 的 `totals` 跨模块又是"模块×人天"求和（同一人跨模块重复计）。建议 daily 侧更名 `active_user_days` 并在文档加粗。
18. **`db/init.py` 零测试覆盖** → conftest 用 `httpx.ASGITransport`（`:86`）显式不跑 lifespan、建表走 `Base.metadata.create_all`，故 `init_db()` 的补索引路径与 `main.py:23-28` 的降级分支从未被执行。建议加一个直接 `await init_db()` 并断言幂等的用例。
19. **`tests/conftest.py:71-77` 异常路径不 dispose engine** → `drop_all`/`create_all` 抛错时 `engine.dispose()` 不执行，残留连接池。建议 `try/finally`。
20. **`tests/conftest.py:63` `f'CREATE DATABASE "{name}"'` 拼接环境变量** → 测试专用、风险低，建议 `quote_ident` 或库名白名单 `^[A-Za-z0-9_]+$`。
21. **`pyproject.toml:56` `pytest-asyncio>=0.23.0` 无上限且未设 `asyncio_default_fixture_loop_scope`** → session 级与 function 级 async fixture 跨事件循环，0.24+/1.x 会触发弃用警告乃至行为变更。建议加 `asyncio_default_fixture_loop_scope = "function"` 并收紧上限。
22. **`db/__init__.py:26-29` `get_db` 只 yield** → 只读端点（`routers/health.py:87`、`routers/stats.py:147`）会一直持有 `idle in transaction` 直到 session 关闭。建议只读依赖显式 `rollback()`。（异常路径由 `AsyncSession.__aexit__` 关闭并回滚，未发现连接泄漏。）
23. **`config.py:74-191` 数值配置全部无范围校验** → `warm_pool_size` / `saved_artifacts_limit` / `pool_queue_size` / `no_activity_evict_seconds` 等均无 `Field(gt=0/ge=0)`，负值或 0 要到运行时才暴露。
24. **`saved_artifacts.py:139` `turn.saved_at = func.now()`** 依赖后续 `refresh` 取值，脆弱。建议用 Python 侧 `datetime.now(timezone.utc)`。
25. **测试覆盖缺口**（`test_module_stats.py`）：无"同日 active 与 actual 同时 >0"用例；`_at` 固定 hour=10，无本地 `00:30`/`23:30` 日界用例；recorder 的并发首次/重复路径只有端到端断言（`:419-432`）、无单测；`/overview` 查询条数无守护；`:405-413` 的 1000 天用例只断言长度、未守护耗时。

### 索引核对（统计查询）

`module_access_daily` 主键 `(day, session_type)`（`models.py:239-244`）→ 范围扫描命中（`aggregator.py:166-167`）；`ix_conversations_created_at`（`models.py:100` + `init.py:39`）→ 命中（`:178-179`）；`ix_conversation_turns_started_at`（`models.py:158` + `init.py:41`）→ 命中（`:192-193`），join 走 conversations 主键；`stats.py:89-96` 全表 group by（约 1.1k 行/年，可接受）。**唯一未命中**：第 10 条的 `login_name != ""` 非 sargable。

---

## 五、更新后的落地顺序

| 顺序 | 内容 | 变化 |
|---|---|---|
| **1** | 修 1.1（drawio 键）+ 1.2（`str(Enum)`）+ 1.3 残留（收藏元数据快照） | 1.3 主体已修复，剩 3 处小改；1.1/1.2 各 1 行，仍是最省力的用户可见修复 |
| **2** | **数据迁移缺口**：旧 `module_access_log` 未迁移未 DROP（4.4）→ 上线即 `access_count` 归零 | **v2 新增最高优先**，必须在下次发布前处理 |
| **3** | 启动健壮性：`db/init.py` 单事务 + advisory lock（4.1）、失败带 `exc_info` 并联动 `/readyz`（4.2）、`configure_logging` 提前（3.1）、engine 池参数（3.1） | 同为"静默失败"类，排障成本最高 |
| **4** | 安全加固：tar `filter=`（4 处）、`session_id` 白名单与控制端口鉴权、存储 key 校验、`/stats/all` 管理员校验（4.5）、收藏键清洗（4.6） | 容器内 root + full_auto 下，任一路径穿越都是高后果 |
| **5** | 性能组：`to_thread` 化（4.11）、产物流式化（4.12）、overview 查询 10→1（3.2 + 4.10）、recorder 合并往返（4.7）、`orphan_scan` 接线 | 收益随负载增长 |
| **6** | 测试与工具链：测试库隔离（4.13）、依赖声明与 skip 守卫（4.14）、`init_db` 单测（4.18）、pytest-asyncio 配置（4.21）、补 ruff | 无 lint、测试覆盖薄的现状未变 |

> 测试执行约定：后端测试一律在既有 `design-agent-backend` 容器内跑（`/opt/venv/bin/pip install pytest pytest-asyncio aiosqlite` 后于 `/opt/design-agent-backend` 下 `python -m pytest -p no:cacheprovider -q`），禁止宿主机直跑、禁止为测试新建镜像。**注意**：`836ffc6` 之后测试已强制依赖可达的 PostgreSQL，必须在本仓 compose 环境（`docker-compose.yml` 的 `postgres:16-alpine`）内执行。
