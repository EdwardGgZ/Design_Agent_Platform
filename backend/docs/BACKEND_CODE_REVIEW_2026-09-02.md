# 后端代码审查报告 v1（2026-09-02）

> ⚠️ **本报告已被 v2 取代**，请改用 [`BACKEND_CODE_REVIEW_2026-09-03.md`](./BACKEND_CODE_REVIEW_2026-09-03.md)；本文保留作历史记录（记录于提交 `f6c4235`）。
>
> 状态：**只读分析，未修改任何代码**。所有条目待确认后再按「方案 → 确认 → 实施」推进。
> 范围：`backend/app` 全部 71 个 Python 文件（约 13,200 行）+ `tests/` + `pyproject.toml`。
> 方法：主代理通读核心链路（配置/DB/路由/会话/池/存储/统计），两个 code-explorer 子代理补审池容器代理与接口存储层；关键结论已回读源码逐条核实。

---

## 目录

- [一、三个已核实的实证 bug（最优先）](#一三个已核实的实证-bug最优先)
- [二、P0 — 正确性与安全](#二p0--正确性与安全)
- [三、P1 — 性能与可靠性](#三p1--性能与可靠性)
- [四、P2 — 工程质量与可维护性](#四p2--工程质量与可维护性)
- [五、建议落地顺序（按 ROI）](#五建议落地顺序按-roi)

---

## 一、三个已核实的实证 bug（最优先）

### 1.1 drawio 产物永远定位不到 —— 映射键名不匹配

`core/artifacts.py:34-37` 的映射键是 `"drawio"`，但调用方传的是 `SessionType.DRAWIO_SKILL.value`（`"drawio-skill"`）：

```34:37:backend/app/core/artifacts.py
SESSION_ARTIFACT_EXTS: dict[str, tuple[str, ...]] = {
    "design-taste-frontend": ("html",),
    "drawio": ("svg", "png"),
}
```

调用点：

- `session/supervisor.py:936` — `artifact_exts(live.session_type.value)`（进程/容器模式）
- `pool/agent.py:965` — 容器池模式 `/artifacts/upload` 同样调用

**后果链**：未命中 → `artifact_exts` 回退 `("mp4",)`（`artifacts.py:47`）→ 输出标记正则只匹配 `.mp4`、兜底 `rglob` 也只找 mp4 → `.drawio` / `.svg` / `.png` 全部定位不到 → `_register_artifacts` 返回 False（`supervisor.py:939-940` 静默 `except ... return False`）→ `has_artifact` 恒 false：**无预览、无下载、无法收藏、完成数统计恒为 0**。warm_pool 与 container 两条路径都中招。

文件自己的注释（`artifacts.py:33`）恰好警告了这个后果，但键写错了。

**建议**：键改用 `SessionType.DRAWIO_SKILL.value`，或从 `plugins/registry` 的 `SkillConfig` 派生以消除魔法字符串；补单测断言三种 `session_type` 都能拿到非默认扩展名。

### 1.2 `str(Enum)` 的 Python 3.11 陷阱 —— kind / skill 恒为错值

`models.py:206-213`：

```206:213:backend/app/models.py
def artifact_kind_from_session_type(session_type: "SessionType | str") -> str:
    mapping = {
        SessionType.DESIGN_TASTE_FRONTEND.value: "html",
        SessionType.HYPERFRAMES.value: "video",
        SessionType.DRAWIO_SKILL.value: "drawio",
    }
    return mapping.get(str(session_type), "other")
```

mapping 的键是 `.value`，而查表用的是 `str(session_type)`。镜像 `Dockerfile:8` 为 `PYTHON_VERSION=3.11`，在 3.11 下 `class SessionType(str, Enum)` 的 `str(member)` 返回 `"SessionType.DRAWIO_SKILL"` → **恒返回 `"other"`**。

影响面：

- 个人空间所有收藏行 `kind` 恒为 `"other"` → `?kind=html/video/drawio` 过滤永远为空、前端 `ArtifactKind` 分类失效；
- `routers/saved_artifacts.py:296` 的 `skill = str(session_type)` 同坑 → `/stats/all` 的 `by_skill.skill` 输出 `"SessionType.DESIGN_TASTE_FRONTEND"` 这类内部串，与 `saved_artifacts.skill`（`:97` 存的是 `.value`）匹配不上 → 同一技能被拆成两行；
- 该坑 `session/lifecycle.py:76` 已注释过一次，属**版本敏感代码**（3.12+ 行为不同，升级会"自动修复"并掩盖测试缺失）。

**建议**：两处统一用 `getattr(session_type, "value", str(session_type))`；补一条断言 3.11 行为的单测。

### 1.3 收藏的深拷贝副本没有读取入口 —— "收藏不受软删影响"未实现

- `routers/saved_artifacts.py:85-100` 收藏时深拷贝产物到 `saved_storage_key = artifact/{artifact_id}/...`；
- 但**全仓无任何读取端点**消费 `saved_storage_key`，前端预览与下载一律走 `artifactUrl(sid, turnIndex)` → 后端 `routers/sessions.py:713-825` 读的是 `art.storage_key`；
- 而会话软删（`sessions.py:391-395`）与产物裁剪（`supervisor.py:_prune_artifact_turns`）会**物理删除** `art.storage_key`。

**后果**：

1. 深拷贝文件永不被读，存储成本白翻一倍；
2. 会话软删后收藏项点开即 404，与模块文档承诺（"原会话软删清 MinIO 时不影响已收藏作品"）**相反**。

**附带**：`models.py:239-241` 的 `SavedArtifact.artifact_id` 是 `ForeignKey(..., ondelete="CASCADE")`，而视频技能 `retain_artifact_turns=1`（`plugins/registry.py:160`）→ 只要再产出 1 轮，此前被收藏的记录就被数据库**静默级联删除**（无日志无提示），"永久收藏"语义破产。

**建议**：

- 新增 `GET /v1/users/me/saved-artifacts/{id}/content`（复用 `sessions.py:_iterfile` + Range，按 `user_login` 鉴权、读 `saved_storage_key`），前端个人空间改用它；否则应删掉深拷贝逻辑，改为"保留原文件不清理"。
- `artifact_id` 改 `ondelete="SET NULL"`（元数据已冗余在本表）或 `RESTRICT`；`_prune_artifact_turns` 先排除存在收藏引用的产物。

---

## 二、P0 — 正确性与安全

| # | 位置 | 问题 → 影响 | 建议 |
|---|------|-------------|------|
| 2.1 | `pool/admission.py:269` vs `pool/manager.py:116` | `max_live_sessions=16`（默认）与 `warm_pool_size=3` **不联动**：准入层按 16 放槽，池只有 3 个容器 → 第 4 个会话起在 `WarmPool.acquire` 空转 30s 后失败，排队/驱逐/让位机制形同虚设 | 启动时校验并告警；warm_pool 模式下容量取 `min(max_live_sessions, warm_pool_size)` |
| 2.2 | `pool/manager.py:548` | `acquire` 失败路径把槽位**直接置回 `IDLE`**，而 `release` 失败路径会重建容器（`:598-608`）→ `/activate` 半成功（容器内 oh 已起、HTTP 失败/超时）时槽位被复用，上一会话的 oh 仍在内运行 → **跨会话数据串扰** | 失败槽位走与 `release` 相同的"重建容器"策略，不要直接置 IDLE |
| 2.3 | `pool/agent.py:845-850` | `deactivate` **先归档再 `_stop_oh()`**：oh 仍在写工作区与快照时就 tar，打包到半写状态；随后 `rmtree(sdir)` 删掉尚未落盘的快照 → 下次 activate `--resume` 失败或恢复出截断记忆（用户感知"记忆全丢"） | 先 SIGTERM + `wait()`，再归档 |
| 2.4 | `pool/agent.py:515-577` + `:845-865` | 产物/快照/metadata/需求文档四段各自 `except` 吞异常，`/deactivate` 仍无条件返回 `{"status": "deactivated"}` → manager 判定 `reset_ok=True`、清空技能目录、删工作区 → **会话静默丢失且上层零告警**（容器内只有一行 error 日志）。这是会话丢失的最主要路径 | `_save_to_minio` 返回 `(ok, failed_stages)`；关键阶段失败返回 5xx 或 `archived:false`，让 manager 记录/重试/告警 |
| 2.5 | `pool/agent.py:895-915` | `/requirement-docs/sync` **不持 `_active_lock`**，且 `session_id` 在 `await req.body()`（最长 256MB）**之后**才读 → ① 期间换会话会把上一用户源文件 tar 写入新会话目录（跨租户串扰）；② 若期间仅发生 deactivate → `sid=""`，`req_dir` 退化为 module 根，`replace_sources_from_tar`（`document_parser.py:120-122`）会清空该目录 | 整个 handler 持锁；**先**快照 `(sid, type, module)` 再 `await`，全程只用快照；`sid` 为空直接 400 |
| 2.6 | `pool/agent.py:676`、`plugins/{frontend,drawio,hyperframes}/archiver.py` | `tarfile.extractall` 无 `filter=`，`# nosec B202` 只是压制告警 → **Zip-Slip**：存档内容可控时可容器内 root 任意写文件；3.14 起默认语义变更会导致行为突变 | 加 `filter="data"`（3.11.4+ 已 backport，本仓可用）；hyperframes 若含软链需评估后改 `"tar"` 并自行校验成员路径 |
| 2.7 | `pool/agent.py:785`、`:346` | `session_id` / `tenant_id` **未校验**即拼路径（`_reset_requirement_docs` 的 `shutil.rmtree`、`_start_oh` 的 `--cwd`）；控制端口与 WS 端口**无鉴权**，且 `manager.py:393-394` 把端口发布到宿主机 → 可 `rmtree` 删任意目录、让 oh 以 root + full_auto 在敏感目录启动、污染他人 MinIO 存档 | 白名单 `^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$` 并拒绝 `..`/绝对路径；控制端口只绑容器网络或加共享令牌；`env_vars` 改前缀白名单（现仅过滤两个 `OPENHARNESS_*`，仍可注入 `LD_PRELOAD`/`PATH`） |
| 2.8 | `storage/local.py:22,28,35,49,55` | `self._root / key` **零校验**（`..` 或绝对路径可逃出根）。可读链：`supervisor.py:1056` 的 `X-Arti-Filename` 仅 `unquote`、**未取 basename**（容器内文件名由 Agent/LLM 生成）→ 拼入 key（`supervisor.py:953`）→ 再经 `saved_artifacts.py:85` 的 `storage.copy` 落到任意路径 | 统一校验 key（拒绝 `..`/绝对路径）并 `resolve()` 后断言归属；响应头文件名取 basename |
| 2.9 | `deps.py:41-52` + `main.py:200-206` | 身份头 `X-User-Login-Name`（或 `?user_login=`）**无签名可伪造** → 可冒名读/删他人收藏、冒名收藏；`saved_artifacts.py:227-270` 的 `/stats/all` 无管理员校验，全站 `login_name` / 姓名 / 产量对任意人开放 | 网关侧签名注入并校验；`/stats/all` 加管理员白名单；`?user_login=` 回退仅对产物 GET 放开，写接口与统计接口禁用 |

---

## 三、P1 — 性能与可靠性

### 资源泄漏与死代码

- **`session/supervisor.py:1354` `orphan_scan` 是死代码**（全仓无调用点）→ 工作区目录只增不减：`close` 只删自己的 cwd，容器侧 `_reset_oh_cwd` 清的是容器内目录。实现上还在 for 循环内**每个目录开一条 DB session**（`from app import db` 写在循环体内）。建议挂到 lifespan 启动 + 复用日志清理的定期循环，并提到循环外开一次 session。
- **`session/session_log.py`** 同步文件 I/O（`buffering=1` 每次 write 即 flush）跑在事件循环里，高频 delta 合并后仍逐条写。建议后台队列或 `to_thread`。

### 存储与网络

- **`store/session.py:97` `SessionStore` 无缓存**：每次 new 都同步跑 `bucket_exists` + `set_bucket_lifecycle`（两次 S3 往返），MinIO 客户端与连接池无法复用；`sessions.py:401/962/1002`、`deactivate` 路径每次都付。建议参照 `storage/s3.py:113` 的 `_storage_cache` 单例化。
- **`store/session.py:334-368` `_list_sessions_sync` N+1**：每个 sid 一次 `get_object(metadata.json)`。建议一次 `list_objects(recursive=True)` 过滤 `*/metadata.json` 后批量取。
- **`supervisor.py:1049` 产物全量入内存**（`await resp.read()` + `mkstemp` 写盘），视频可达数百 MB，并发即 OOM；`pool/agent.py:972` 的 `path.read_bytes()` 同理。改流式落盘 / `FileResponse`。
- **`pool/requirement_docs.py:64,81`** 每轮 reconcile 新建两个 `aiohttp.ClientSession` → 无连接复用，fd / TIME_WAIT 累积；`:94-141` 协程内同步调 Minio → 阻塞后端 event loop。共享 session + `to_thread`。
- **`pool/agent.py:89-110`** 每次取 MinIO 客户端都做一次 `bucket_exists`，activate 链路调 3 次 → 激活多出数百毫秒且强依赖 MinIO。进程内只 ensure 一次（带 TTL/重试标记）。
- **`routers/saved_artifacts.py:88,130`** 路由内同步 `storage.copy/delete`（boto3 + shutil 大文件）→ 收藏大视频阻塞全站数秒。`asyncio.to_thread`。
- **`routers/saved_artifacts.py:214-323` `/stats/all`** 两张大表全量 GROUP BY 且 `by_user` 不分页 → 响应随用户数线性增长。加分页 / top-N / 预聚合。

### 阻塞 I/O（池容器内）

- **`pool/agent.py:492-578`** `collect_files` / `create_archive` / `put_object` **全程同步**，与 WS 转发跑在同一 loop（`:1129` 的 `gather`）→ 大存档上传期间 oh 转发与心跳全冻结。逐个 `asyncio.to_thread`。
- **`pool/agent.py:566-575`** 快照/产物/需求文档先 tar 进 `BytesIO` 再上传，视频工作区可达 GB → 内存峰值数倍于工作区、容器 OOM。落临时文件后流式 `put_object`。
- **`pool/agent.py:904-906`** 先 `await req.body()` 读完正文才判 413（上限 256MB）→ 限流形同虚设，内存先被打满。先校验 `Content-Length` 或流式按字节计数中止。
- **`pool/agent.py:369-411`** stdout 缓冲只按 500 行裁剪，单项可达 64MB（`_OH_STDOUT_LIMIT`）→ 无 WS 客户端期间内存无上限。改按累计字节（如 8MB）裁剪。
- **`pool/agent.py:757,837,870`** activate/deactivate/reset 持 `_active_lock` 执行完整存档/恢复（分钟级）→ 并发 reset 只能排队、后端超时后状态不一致。状态置位与重活分离，重活带超时后台执行。

### 数据库

- **`db.py:14` 引擎零调优**：`create_async_engine(settings.db_url)` 未设 `pool_size` / `max_overflow` / `pool_pre_ping` / `pool_recycle`。asyncpg 默认 5 + 10，长连接被网关/防火墙切断后首请求失败；高并发下容易打满（每个 REST 请求 + 每个 WS 各占一条）。建议显式配置并与实际并发对齐。
- **`routers/stats.py:121,130`** `/overview` 调 `distinct_users` 4 次（3 模块 + totals）= 8 条查询。可用一次窗口取数在 Python 侧按模块去重（与 `aggregate_window` 同套路）降到 2 条。
- **`/daily?days=1000` 无保护**：整窗数据全量拉进内存分桶。建议对大窗口加保护（>90 天降采样或警告）。
- **`core/artifacts.py:99-104`** 兜底定位对整工作区 `rglob` 并逐项 `stat()`，含 `node_modules` / `.git` → 大工程每轮次全量扫描。复用 skip_patterns 剪枝、限深度与数量。

### 语义与体验

- **`session/turn.py:66`** `pump_ready` 用 `turn_timeout_seconds`（900s）做就绪 deadline，而 `_await_ready` 只有 15s → WS 握手要等 15 分钟才报错。建议独立的 `startup_ready_timeout`（如 60s）。
- **`session/turn.py:640`** `except ConnectionError` 只对 warm_pool 桥接生效（`pool/bridge.py:86`），container 模式抛的是 `BackendProcessError`（`runtime/container.py:240`）→ 走通用 `except Exception`，不调 `_handle_crash`，会话不收敛 COLD。统一捕获 `BackendProcessError`。
- **`routers/ws.py:61-65`** `_emit_backend_failed` 名为"发送失败帧"实际只打点，调用后仅 `close(3001)` → 客户端只看到关闭码、拿不到失败原因。补发错误帧或改名 + 调用方补发。
- **`routers/sessions.py:295-297`** 日配额按 **UTC** 归日（北京时间 08:00 重置），与统计模块的 Asia/Shanghai 口径不一致。复用 `stats/aggregator.py` 的 `today_in_tz()` / `day_bounds()`。
- **`routers/sessions.py:917-936`** 每次 deactivate 同步全量 `save_session`（含 tar 打包上传）→ 切换/停用体感明显变慢。建议异步化或仅在 close 时存档。

---

## 四、P2 — 工程质量与可维护性

### 工具链与测试

- **无静态检查配置**：仓库无 ruff / mypy / pre-commit（`pyproject.toml` 只有 pytest 段），但代码里已有 `# noqa: BLE001` 注释。建议先上 ruff 的 E/F/I 规则，再逐步收紧。
- **`session/turn.py` 整个 `TurnHandler` 类体多一级缩进**（8 空格，ruff E117 可直接抓到）；文件内还引用了未导入的 `AsyncSession` / `LiveSession`（靠 `from __future__ import annotations` 不报错，类型检查会失败）。
- **测试覆盖极薄**：`tests/` 只有 `test_module_stats.py` 一个文件。以下全是纯逻辑、无外部依赖，单测成本极低，且能同时锁死第 1.1 / 1.2 条 bug：
  - `pool/admission.py` — 队列 FIFO、驱逐、配额
  - `stats/aggregator.py` — 分桶、时区归日、`user_count` 不可加
  - `core/artifacts.py:artifact_exts` — 三种 session_type
  - `models.py:artifact_kind_from_session_type` — 3.11 的 `str(Enum)` 行为
  - `session/lifecycle.py:transition` — 状态机迁移
  - `core/document_parser.py` — tar 打包/覆盖

### 初始化与配置

- **`main.py:18` `configure_logging()` 在 lifespan 内才调用**，而插件路由挂载与 `logger.info("已挂载插件路由")` 发生在模块导入期（lifespan 之前）→ 早期日志按 root 默认 handler 输出，启动问题难排查。建议在模块导入期先配置。
- **`main.py:41-48` 与 `models.ModuleAccessLog` 双份定义表结构**：建表 DDL 手写一份、ORM 模型一份，加列需同步两处。建议保留 ORM 模型（测试依赖 `create_all`），把显式 DDL 收敛为"仅索引"。
- **指标手工加减**：`SESSIONS_LIVE` / `POOL_BACKENDS_LIVE` 的 inc/dec 散落在 `supervisor.py` 与 `turn.py` 共 7 处，易漏。建议收敛到生命周期钩子，或定期 `Gauge.set(len(...))`（`live_count()` 已存在）。
- **`main.py:201` 中间件跳过 `/metrics`** → 指标端点无鉴权（内网部署可接受，需确认网关策略）。

### 重复代码与坏味

- **两份内存解析实现行为不一致**：`runtime/container.py:32` `_mem_to_bytes`（不支持 `2.5g`、非法值抛异常）vs `pool/manager.py:46` `_parse_mem_limit`（支持小数、非法值回退 0）。合并到一处。
- **三个 archiver 的 `create_archive` / `extract_archive` 字节级重复**（`plugins/base.py:50-73` 已定义接口）→ 抽 `BaseArchiver` 基类，子类只覆写 `collect_files`。
- **`core/document_parser.py:79-172`** 六个 tar 打包/覆盖函数逻辑高度重复 → 参数化为 `_collect/_replace(predicate)`；`:116-141` 先 unlink 旧文件再解压，中途失败不可回滚 → 先解到临时目录再原子替换。
- **`plugins/frontend/archiver.py:30-38`** skip 只按 basename 匹配且不剪枝（hyperframes 已按 parts 剪枝）→ 同一份 `WORKSPACE_SYNC_IGNORE` 两种语义、node_modules 全遍历。统一剪枝实现。
- **`pool/agent.py` 1137 行单文件** + 大量模块级全局可变状态 → 按「进程管理 / MinIO 存档 / HTTP 路由 / WS 转发」拆分。
- **`routers/health.py:88`** 注入 `Depends(get_db)` 却只用 `_db_ok()`（另开连接）→ 每次就绪探针白占一条 DB 连接；`:48-58` `_probe_cache` 无容量上限、失败结果同样缓存 5s → 故障期就绪状态滞后（失败应短 TTL 1s）。
- **`pool/manager.py:418,419,473,488,551`** 用 `asyncio.get_event_loop().time()` → 改 `asyncio.monotonic()`（避免 deprecation 与语义歧义）。
- **`schemas.py:215-227`** `SavedArtifactResponse` 对外暴露 `saved_storage_key` / `storage_kind` → 前端耦合存储布局，迁移存储时无法改键。只回 id，下载走专用端点。
- **`pool/agent.py:607`** 回退分支硬编码三个 session_type 字面量 → 新增技能静默走错分支，改为从 `plugins/registry` 读已注册类型。
- **`pool/agent.py:1036-1070`** `timeout` / `context_window_tokens` 等无条件覆写 settings.json → 容器内手工调参每次启动被抹掉。仅在键缺失时写默认值。
- **`session/lifecycle.py:62-72`** 缺 CREATING / WARM → FAILED 的转换边 → 失败态只能经 COLD 中转、易被中间态覆盖。补全 FAILED 入边。
- **`session/recovery.py:60-72`** 每次重连 O(n) 遍历 `list_live()` 做字符串比较 → supervisor 侧维护 `conversation_id → live` 索引即可 O(1)。
- **`pool/agent.py:603-604,620-621,679-681,712-714`** `except S3Error` 把所有 S3 错误当成"存档不存在" → 网络/权限故障被误判为"无存档"，静默降级为新会话。应区分 `NoSuchKey` 与其他错误并重试/上报。

---

## 五、建议落地顺序（按 ROI）

| 顺序 | 内容 | 理由 |
|------|------|------|
| **1** | 修三个实证 bug（1.1 / 1.2 / 1.3） | 各 1–5 行改动，直接修复用户可见功能：drawio 预览与收藏、个人空间分类、收藏失效 |
| **2** | 补单测基建：admission / aggregator / `artifact_exts` / `artifact_kind_from_session_type` / `transition` / `document_parser` | 纯逻辑零外部依赖，成本极低；同时锁死第 1 组的回归 |
| **3** | 容量自洽（2.1）+ 归档失败可见（2.4） | 两处都是"静默失败"，线上最难查、排查成本最高 |
| **4** | 安全加固：tar `filter=`（2.6）、`session_id` 白名单与控制端口鉴权（2.7）、存储 key 校验（2.8）、身份签名与 `/stats/all` 鉴权（2.9） | 容器内 root + full_auto 的组合下，任一路径穿越都是高后果 |
| **5** | 性能组：`SessionStore` 单例、产物流式化、DB 池调优、`to_thread` 化、`orphan_scan` 接线 | 收益随负载增长显现，改动面相对可控 |

> 测试执行约定：后端测试一律在既有 `design-agent-backend` 容器内跑（`/opt/venv/bin/pip install pytest pytest-asyncio aiosqlite` 后于 `/opt/design-agent-backend` 下 `python -m pytest -p no:cacheprovider -q`），禁止宿主机直跑、禁止为测试新建镜像。
