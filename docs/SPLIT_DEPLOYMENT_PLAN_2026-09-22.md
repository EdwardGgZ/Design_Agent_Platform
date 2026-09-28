# UI 原型服务拆分部署方案（容器池共用的三条路线）

2026-09-22 起草 · 2026-09-23 实施路线 A。**当前形态以文末「实施记录②」为准** ——
①（同一份源码构建两次、产物挂载进复用镜像）已被否决，本节 §4.3 表格里提到的
`docker-compose-ui.yml` / `dist-ui` / `build:ui` 均已不存在。

已确认的两条约束（来自你的选择）：

| 约束 | 含义 |
|---|---|
| **同一宿主机，两套并存** | 新服务与老平台同时运行在一台机器上，互不干扰 |
| **共用老平台那一个池** | 不新建池、不额外申请容器额度，复用现有的 `oh-pool-0..N-1` |

---

## 0. 结论速览

| 路线 | 形态 | 新增容器 | 改代码 | 满足「共用池」 | 满足「独立服务」 | 状态 |
|---|---|---|---|---|---|---|
| **A** | 不新增 backend，只新增**入口** | +1 个 nginx（或 0） | 2 处常量 + 新 compose | ✅ 字面完全共用，无任何新机制 | ⚠️ 只有前端独立，后端与数据共享 | ✅ **已实施 A2** |
| **B** | 新 backend **借用**老 backend 的池 | +1 backend + 1 前端 | 中量（约 400 行，两栈都改） | ✅ 共用，但需新增「借用」接口 | ✅ 后端进程 / DB / 生命周期独立 | 未实施，见 §5 |
| **C** | 新 backend + **自己的小池** | +1 backend + 1 前端 + 3 池容器 | **0**（只加配置与新 compose） | ❌ 不共用（这是代价） | ✅ 最彻底 | 未实施，见 §6 |

**结论**：两条约束在 A 下**天然成立** —— 池本来就是一个 backend 进程内的对象，不是可共享的基础设施；A 根本不引入第二个 backend。代价是新服务与老平台**共享会话库、统计、故障域**。

**B 是唯一同时满足两条约束的做法**，但「共用」必须靠一套新增的跨进程借用协议实现。要不要走 B，取决于 §3 的那个问题。

---

## 1. 现状：容器到底是怎么被管理的

### 1.1 宿主机上跑着三类容器，来源完全不同

| 类别 | 谁创建的 | 名字 | 数量 | 销毁方式 |
|---|---|---|---|---|
| 基础设施 | `docker-compose.yml`（项目名 `design-agent-platform`，见 [docker-compose.yml:8](../docker-compose.yml#L8)） | `openharness-postgres`、`openharness-minio`、`design-agent-backend`、`openharness-design-frontend` | 4 | `docker compose down` |
| 网关 | `docker-compose-gateway.yml`（**独立项目**，无 `name:` 键） | `design-agent-gateway` | 1 | 它自己的 compose |
| **池容器** | **backend 进程自己**，经 `/var/run/docker.sock` 调 Docker API（[manager.py:291](../backend/app/pool/manager.py#L291) `_create_container`） | `oh-pool-{0..N-1}` | `WARM_POOL_SIZE`（默认 3） | **backend 的 `shutdown()`** |

关键点：**池容器不受 compose 管理**。`docker compose down` 不会碰它们，compose 里也看不到它们。它们只存在于 backend 进程的 `WarmPool._slots: list[PoolSlot]` 里（[manager.py:126](../backend/app/pool/manager.py#L126)）。

所以「三个服务一起十个容器」的准确说法是：**4 个 compose 容器 + 1 个网关 + 10 个池容器**，而池那 10 个是**一个 backend 进程私自持有**的。

### 1.2 池容器的一生

```
initialize()                       创建 N 个，逐个 create+start，命名 {prefix}-{i}
   ↓                              （每个占 4g 内存 / 2 核 / 512 pids）
IDLE  ──acquire()──→  ACTIVE       activate 容器 → put_archive 注入该 session_type
   ↑                                的技能包 → 起 oh 子进程
   └──release()──────────────────── deactivate（存档到 MinIO + 停 oh）→ clear_skills
                                    → 回 IDLE（reset 失败则 remove + 重建）
shutdown()                         先 reset ACTIVE 槽，再 **remove 全部容器**
```

三个对「共用」有决定性影响的细节：

1. **一个容器同一时刻只能承载一个会话。** 容器内 agent 有硬守卫：`/activate` 时若已 active 直接 409 `pod already active`（`app/pool/agent.py`）。因此**池大小 = 全局同时在线的会话上限**，准入层的 `effective_max_live_sessions()` 直接返回 `settings.warm_pool_size`（[admission.py:57](../backend/app/pool/admission.py#L57)）。超出的请求进 FIFO 队列（32 个、15 秒），再超 503。
2. **容器参数在「创建时」固化。** `_create_container` 把 `MINIO_*`、`SESSION_MINIO_BUCKET/PREFIX`、bind 挂载的宿主源码目录（`_discover_host_dirs()`，[manager.py:205](../backend/app/pool/manager.py#L205)）、镜像、资源限额、网络、标签一次性写进容器。**改 backend 配置不会影响已存在的池容器，只有重建才生效。**
3. **池不是「按模块分」的。** N 个容器同构，模块差异只在 acquire 时 `put_archive` 注入哪套技能。所以「三个服务共用十个容器」从来不是容器级隔离，而是**注入物**级隔离。

### 1.3 为什么两套并存会互相删容器

三个标识是**全局固定字符串**，没有任何实例命名空间：

| 标识 | 值 | 位置 |
|---|---|---|
| 清理用的过滤标签 | `oh.pool=warm` | [manager.py:187](../backend/app/pool/manager.py#L187) |
| 名称前缀 | `oh-pool`（`warm_pool_container_prefix` 默认值） | [manager.py:120](../backend/app/pool/manager.py#L120) |
| 发布到宿主的 WS 端口 | `9200 + i` | [manager.py:403-404](../backend/app/pool/manager.py#L403-L404) |

而 `initialize()` 在 backend 启动时**无条件**执行，第一步就是：

```python
# manager.py:179 _cleanup_stale_containers()
existing = await self._docker.containers.list(all=True, filters={"label": ["oh.pool=warm"]})
prefix = f"{self._prefix}-"                      # "oh-pool-"
for c in existing:
    if not name.startswith(prefix): continue      # ← 唯一的防线
    await c.delete(force=True)
```

于是：

- 第二个 backend 用默认配置启动 → 列出老 backend 的 10 个容器 → 前缀判定通过 → **全部强删**。老平台在线会话瞬间全断。
- 反向同理：老 backend 重启会删掉新栈的池容器。
- **诱人的错误做法**：把新栈前缀改成 `oh-pool-ui`。`"oh-pool-ui-0".startswith("oh-pool-")` 为 **True** → 照样被删。前缀必须**不以 `oh-pool-` 开头**（例如 `oh-ui-pool`）。
- 附带损伤：`PortBindings` 把 `9200+i` 发布到 `0.0.0.0`，第二个 backend 创建容器时**必然失败**（`address already in use`）→ 槽位 `DEGRADED` → 该槽永久不可用。

### 1.4 「共用池」为什么不能直接实现

不是连接能力的问题（新 backend 只要和老 backend 的容器在同一 docker 网络，就能按 `oh-pool-3` 这个名字连上），而是**缺一本账**：

- 「哪个槽被谁占了」只存在于**那个 backend 进程的内存**里（`ContainerPool._slots: dict[str, str]`）。
- 第二个 backend 看不见这本账，既不知道要避开哪些槽，也不知道能不能归还。
- 更要命的是池容器的 `shutdown()` 会 `remove` 全部容器（[manager.py:270-287](../backend/app/pool/manager.py#L270-L287)）。**只要第二个 backend 优雅关闭一次，共享池就整个消失**。

---

## 2. 两条约束翻译成架构约束

| 你的表述 | 工程含义 |
|---|---|
| 同一宿主机，两套并存 | 两套的东西**不能重名**：compose 项目名、容器名、池容器名前缀、docker 网络、宿主端口、MinIO bucket、DB 名。（§6.1 有完整清单） |
| 共用老平台那一个池 | **必须只有一个 backend 持有池**。两个 backend 同时持有 = 两本账 = 互删。 |
| 不能直接再给十个容器 | 池容量是全局额度，不是每套一份。真正的增量只能是**无状态轻量容器**（nginx 几十 MB）。 |

三者合起来推出：`共用池` + `不能多给容器` 指向「**只有一个 backend**」；而「独立后端进程」与前两条**直接冲突**。这就是 §3 那个问题的由来。

---

## 3. 决定性的一问

> **新服务需不需要自己的会话库、自己的统计数据、自己独立于老平台的重启/升级节奏？**

- **不需要** → 走 **A**（已实施）。你要的其实是「一个属于 UI 模块的独立入口 + 独立前端构建物」，后端复用。
- **需要** → 走 **B 或 C**，必须在「共用池」与「独立后端」之间二选一或额外付代价。

---

## 4. 路线 A（推荐）：单 backend，双入口 ✅ 已实施

### 4.1 形态

```
                        ┌─ /design_agent/ ─→ design-frontend(5175:80) ─┐
浏览器 → gateway :8848 ─┤                                               ├─→ backend:8001 ─→ 池容器(共享)
                        └─ /design_ui/    ─→ design-ui-frontend(5176:80)┘
                                                                        └─→ postgres / minio（同一份）
```

池容器数量：**不变**。新增容器：**1 个 nginx**（纯静态 + 反代）。

### 4.2 A1：最小改动（未采用，备查）

只要「第二条入口」而不要求新前缀，可在 gateway 多开一个 `server { listen 81; }` 或直接复用
`/design_agent/` 同一个 upstream —— 前端、后端、compose 全部零改动。限制：两条入口共用同一份
dist，UI 上一模一样。

### 4.3 A2：独立前缀 `/design_ui/`（已实施；下表是**初版机制**，已被「实施记录②」取代）

改动点与落地结果：

| # | 文件 | 改动 |
|---|---|---|
| 1 | [frontend/vite.config.ts:20-22](../frontend/vite.config.ts#L20-L22) | `base` 改为按 `--mode` 查表：`production → /design_agent/`、`design_ui → /design_ui/`（[:32](../frontend/vite.config.ts#L32)） |
| 2 | [frontend/src/utils/constants.ts:10](../frontend/src/utils/constants.ts#L10) | `API_BASE_PATH` 由字面量改为 `import.meta.env.BASE_URL.replace(/\/$/, '')` |
| 3 | [frontend/package.json:9](../frontend/package.json#L9) | 新增 `build:ui` 脚本 |
| 4 | [docker-compose-ui.yml](../docker-compose-ui.yml) | **新增**单服务栈 |
| 5 | [nginx/gateway.conf](../nginx/gateway.conf) | 新增 upstream 与 `location /design_ui/` |

**为什么只要改这两处常量**：其余前缀引用全部从 `base` 派生 —— [router.tsx:66](../frontend/src/router.tsx#L66) 的
`basename={import.meta.env.BASE_URL}`、`registry.tsx` 的 `stripBasePath`、`index.html` 的 `%BASE_URL%`
（含 `src="%BASE_URL%GuipAPI.xc2.js"`）。**唯独 `API_BASE_PATH` 曾是独立字面量** —— 只改 `base` 而漏改它，
页面能正常打开、静态资源正常，但**所有 API/WS 调用 404**，症状极隐蔽。现在它改为读 `BASE_URL`，与 `base`
同源，这个分叉从根上消掉了。

**网络是这一步的核心**：前端 nginx 要按容器名 `backend` 反代 8001，就必须和老 backend 同网。所以新前端
**不建自己的网络**，而是以 `external: true` 加入主栈的 `design-agent-platform_default`（名字由主栈
`name: design-agent-platform` 决定，也正好等于 `WARM_POOL_NETWORK` 默认值）。因此**新栈依赖主栈先启动**。

**CSP 不受影响**：改前缀不改 `index.html` 的内容（它没有内联脚本），`nginx.conf.template` 里 `script-src`
的 `'self'` 与内联哈希都与路径无关。

**CORS 不受影响**：两个入口都经网关 `:8848`（或直连 `:5175`/`:5176`）**同源**访问 —— 前端 nginx 已把
`/v1` 同源反代掉，浏览器不会发起跨域请求。仅当日后把新入口挪到**不同 host/port 且让浏览器直连后端**时，
才需要往 `CORS_ORIGINS` 追加来源。

### 4.4 A 的账

| 项 | 值 |
|---|---|
| 新增容器 | 1 个 nginx（几十 MB），**池容器 0 增量** |
| 并发额度 | 两个入口**抢同一份** `WARM_POOL_SIZE`（这正是「共用」的含义） |
| 数据 | 共享同一个 postgres / minio；会话列表、统计、收藏都是同一份 |
| 故障域 | 同一个 backend：老平台升级 = 新服务中断 |
| 回滚 | 删掉 gateway 的 location + `docker compose -f docker-compose-ui.yml down` |

---

## 5. 路线 B（备选，未实施）：新 backend 借用老 backend 的池

### 5.1 唯一的注入点（这让 B 比看上去便宜）

所有拿池对象的地方都经过同一个异步访问器：

```python
# backend/app/pool/manager.py:722
async def get_warm_pool() -> WarmPool: ...
```

调用方：[admission.py:38-42](../backend/app/pool/admission.py#L38-L42)、`app/session/supervisor.py:139-141`、
`app/pool/requirement_docs.py:160-162`、`app/main.py:66`。

因此**只要让 `get_warm_pool()` 按配置返回一个「远端池」对象，其余业务代码一行不用改** —— 前提是该对象
实现 `WarmPool` 的公开面：

`initialize()` / `shutdown()` / `acquire(session_id=, tenant_id=, session_type=, extra_args=, env_vars=, skill_names=)` /
`release(slot_index, timeout=)` / `get_slot()` / `get_status()` / `get_session_slot()` / `id_to_index()` / `set_model()`
（签名见 [manager.py:139-685](../backend/app/pool/manager.py#L139-L685)；返回的 `PoolSlot` 需带
`index / container_name / control_url / ws_url / state`）

### 5.2 需要新增的东西

**老栈（池宿主）** —— 新增 `backend/app/routers/internal_pool.py`：

```
POST /internal/pool/borrow   {session_id, tenant_id, session_type, extra_args, env_vars, skill_names}
                          → 200 {slot_index, container_name, control_url, ws_url} | 503 {reason}
POST /internal/pool/return   {slot_index, session_id} → {ok}
GET  /internal/pool/state    → {size, idle, active, borrowed, queue_len}
```

配套改动：

- `manager.py`：`_slots` 需能标记「外借」状态（`BORROWED` + owner），`acquire` 跳过外借槽；
  `_cleanup_stale_containers()` 必须跳过外借槽（否则老栈一重启，借出去的容器被删）。
- **`shutdown()` 必须改**：remote 语义下只归还、**绝不 remove**（[manager.py:281](../backend/app/pool/manager.py#L281) 那段是致命的）。
- 鉴权：内部共享 token（header），路由**只在容器网络内可达，不经网关暴露**。当前 `pool/agent.py` 的控制面是无鉴权的，别把同样的形态复制到 backend 上。

**新栈（借入方）** —— 新增 `backend/app/pool/remote.py` 实现 `RemoteWarmPool`（HTTP 客户端 + 本地缓存），
外加：`get_warm_pool()` 按 `settings.pool_mode == "remote"` 分支返回它；`initialize()`/`shutdown()` 走 remote
分支跳过创建与删除；新栈需 `networks: [design-agent-platform_default] external: true`（borrow 返回的
`control_url`/`ws_url` 是**容器名形式**：`http://oh-pool-3:9003`、`ws://oh-pool-3:9200/ws`）。

### 5.3 必须知道的失败模式

| 场景 | 后果 | 对策 |
|---|---|---|
| 老栈停机 / 重启 | 新服务借不到新容器，也归还不了 | 老栈必须先改 §5.2 的 `shutdown` |
| 老栈 `_cleanup_stale_containers()` | 借出的容器被强删 | 老栈必须标记并跳过外借槽 |
| 新栈进程崩溃 | 容器永久停在 `borrowed`（**租约泄漏**） | borrow 带 TTL + 老栈定期回收 |
| 老栈扩容/重建池 | 槽索引与容器名错位 | 重建时拒绝 borrow；新栈按 `container_name` 幂等 |
| 容器里的东西 | **借来的容器跑的是老栈 bind 挂载的 `/opt/design-agent-backend` 与 MinIO bucket/prefix**（创建时固化） | 设计上的既成事实 |
| 排障 | 日志横跨两个 backend | 给借出的容器打 owner 标签 |

---

## 6. 路线 C（逃生舱，未实施）：独立 backend + 独立小池

若「独立服务」优先于「共用池」，这是**零代码改动**的做法：新建一套 compose + .env，老栈一个字不改。

### 6.1 命名空间隔离清单（逐项都是必须的）

| 项 | 老栈 | 新栈 | 位置 | 注意 |
|---|---|---|---|---|
| compose 项目名 | `design-agent-platform` | `design-agent-ui` | [docker-compose.yml:8](../docker-compose.yml#L8) 的 `name:` | 决定默认网络名 |
| **池容器名前缀** | `oh-pool` | `oh-ui-pool` | `warm_pool_container_prefix`，**compose 未透出，需补 env** | ⚠️ **绝不能用 `oh-pool-ui`** |
| 池容器标签 | `oh.pool=warm` | 建议 `oh.pool=warm-ui` | [manager.py:187](../backend/app/pool/manager.py#L187) + `_create_container` 的 `Labels`（硬编码） | 可不动：前缀守卫已把两者分开 |
| docker 网络 | `design-agent-platform_default` | `design-agent-ui_default` | `WARM_POOL_NETWORK` | |
| 控制 / WS 端口基 | 9000 / 9200 | 9100 / 9300 | `warm_pool_control_port_base` / `warm_pool_ws_port_base`，**需补 env** | 保留 `PortBindings` 时才必须错开 |
| 4 个 `container_name` | 见 §1.1 | 全部加后缀 | [docker-compose.yml:20](../docker-compose.yml#L20)、[:39](../docker-compose.yml#L39)、[:57](../docker-compose.yml#L57)、[:170](../docker-compose.yml#L170) | 不改直接 `Conflict` |
| 宿主端口 | `5175:80` | `5176:80` | [docker-compose.yml:187](../docker-compose.yml#L187) | |
| Postgres | `${POSTGRES_DB:-dap}` | `dap_ui` | compose env | **独立库 = 独立数据** |
| MinIO bucket / 前缀 | `design-agent` / 空 | `design-agent-ui` | `S3_BUCKET`、`SESSION_MINIO_PREFIX` | **创建池容器时固化**，两栈绝不能混用同一批容器 |

### 6.2 资源账

`WARM_POOL_SIZE × (CONTAINER_MEM_LIMIT=4g, CONTAINER_CPUS=2)`，新建 3 个 = **12G 内存 / 6 核**。

⚠️ **动手前先确认宿主机内存**：老栈若 `WARM_POOL_SIZE=10`，光池就占 40G（20 核）。

### 6.3 代价

并发额度不再共享（互不挤占，也互不借用）；镜像/代码升级做两遍；数据两套。
**好处**：真正独立的重启/升级/回滚，且对现有代码零改动。

---

## 7. 三条路线都该修的两处（既有问题，本次未动）

### 7.1 删掉池容器的 `PortBindings`

[manager.py:403-404](../backend/app/pool/manager.py#L403-L404)：

```python
container_config["HostConfig"].setdefault("PortBindings", {})
container_config["HostConfig"]["PortBindings"][f"{slot.ws_port}/tcp"] = [
    {"HostPort": str(slot.ws_port)}
]
```

**没有任何代码使用这些宿主端口** —— backend 连接池容器一律走容器名：`ws_url = f"ws://{self.container_name}:{self.ws_port}/ws"`（[manager.py:97](../backend/app/pool/manager.py#L97)）。而它带来两个实打实的问题：

1. **两栈并存的头号冲突源**：`0.0.0.0:9200` 第二个栈必冲突 → 容器创建失败 → 槽位 `DEGRADED`。
2. **把无鉴权的控制面暴露到宿主机**：池容器的 `/ws` 端点（`app/pool/agent.py` 的 `_build_ws_app()`）**没有任何鉴权** —— `await ws.accept()` 之后直接把收到的文本写进 `oh` 子进程的 stdin。谁连上宿主 `9200+i`，谁就能在这个容器里驱动一个完整的 agent 会话。

> 注：[README.md](../README.md) 端口表里 `oh-pool-{0..N-1}` 那行写着「不对外发布」，**与代码实际行为不符**。
> 这句要么改代码（删 PortBindings），要么改文档。

### 7.2 池容器 `/ws` 应加共享 token

即使不发布端口，**同一 docker 网络内的任意容器**都能连上 `oh-pool-3:9200/ws` 并注入指令。建议 backend 在
`_create_container` 时生成随机 `WS_TOKEN` 注入容器 env，agent 侧校验；WS 代理链（`app/routers/ws.py`）带上。
属中等改动。

---

## 8. 验证与回滚（⚠️ 本节是 A2 初版的步骤，命令里的 `docker-compose-ui.yml` / `dist-ui` 已不存在；现行步骤见「实施记录②」的形态表与 `design-ui-frontend/README.md`）

> 后端测试**一律在既有的 `design-agent-backend` 容器内跑**，禁止宿主机直跑、禁止为测试新建镜像。

### 8.1 A2 的上线顺序

1. `cd frontend && npm run build:ui`（产出 `frontend/dist-ui`）
2. `docker compose -f docker-compose-ui.yml up -d`（需主栈已运行，网络是 external）
3. `docker compose -f docker-compose-gateway.yml up -d --force-recreate gateway`

```bash
# 1) 新入口通
curl -sI  http://localhost:8848/design_ui/            # 200 + text/html
curl -s   http://localhost:8848/design_ui/healthz      # 后端健康（证明反代链路通）
# 2) 老入口没被弄坏
curl -sI  http://localhost:8848/design_agent/          # 200
# 3) 「没有多给容器」的证据
docker ps --format '{{.Names}}' | grep -c '^oh-pool-'  # 应与改动前一致
# 4) 浏览器：/design_ui/ → 建会话 → 真实一轮生成
#    Network 面板里请求路径应为 /design_ui/v1/...（若是 404，见 §4.3 那处常量）
```

**回滚**：删掉 gateway 的 `location /design_ui/` → recreate gateway → `docker compose -f docker-compose-ui.yml down`。

### 8.2 路线 C 的关键回归（若日后采用）

```bash
docker compose -f deploy/ui/docker-compose.yml up -d
docker ps --format '{{.Names}}' | grep '^oh-ui-pool-'   # 新栈 3 个
docker ps --format '{{.Names}}' | grep '^oh-pool-'      # 老栈 10 个仍在 ← 互删回归
# 再重启一次新栈 backend，重复上面两条 —— 专门验证老栈容器没被新栈的
# _cleanup_stale_containers() 删掉
```

### 8.3 与本次拆分无关、但仍未验证的一条

`SessionType` 是原生 PG ENUM，删 Python 枚举成员**不会**改动数据库类型。存量行仍会让会话列表/详情抛
`LookupError` → 500。部署前在服务器上跑：

```sql
SELECT session_type, count(*) FROM conversations GROUP BY session_type;
```

---

## 9. 诚实清单：本文档未能验证的东西

1. **本机没有执行环境** —— 无 docker、无 `frontend/node_modules`、无 psql。本文档里的验证命令**一条都没在本机跑过**；
   所有代码位置引用来自静态阅读。前端唯一能做的机械检查是「花括号/引号配平」这类文本级校验。
2. **工作区状态（2026-09-23 更新）**：当前 `/Users/zhangyufan/Downloads/Design_Agent_Platform-main` 是
   **原始完整版本**（用户确认）。此前几轮的裁减改动 —— CSS 清理、`aggregator.py` 的 totals 收紧、
   `SavedTab.tsx` 的 `kind === 'video'` 移除等 —— **都不在树上**，它们与本次「拆入口」是两条独立的
   工作流。**注意**：`SavedTab.tsx:114` 的 `item.kind === 'video'` 在**当前原始版本里是合法的**
   （`ArtifactKind` 联合类型仍含 `'video'`），不会导致 `tsc -b` 失败；只有当执行「三模块裁成单模块」
   那一步、把联合类型收缩之后，它才会变成 TS2367 硬错误。
3. 待你在服务器上确认的事实：
   - `docker network ls | grep design` 的实际网络名（应为 `design-agent-platform_default`）
   - `docker info` / `free -g`：宿主机内存能否容纳两套（§6.2）
   - 线上 `.env` 里 `WARM_POOL_SIZE` 的**真实值**（默认值是 3，但你说过「十个容器」）
   - `oh.pool` 这个标签除 `_cleanup_stale_containers()` 外是否还有别的消费者（运维脚本、监控）
4. 路线 B 的工作量估计（约 400 行）是**改动点数量的量级估计**，不是精确工时。

---

## 实施记录①（2026-09-23）：路线 A2 原型 —— **已被下方②取代；本节提到的文件均已不存在**

**未触碰后端、未触碰容器池。** 改动清单：

| 文件 | 性质 | 内容 |
|---|---|---|
| [frontend/vite.config.ts](../frontend/vite.config.ts) | 改 | `base` 改为按 `--mode` 查表（[:20-22](../frontend/vite.config.ts#L20-L22)）；默认分支仍 `/design_agent/`，dev 与主栈行为不变 |
| [frontend/src/utils/constants.ts:10](../frontend/src/utils/constants.ts#L10) | 改 | `API_BASE_PATH` 改为 `import.meta.env.BASE_URL.replace(/\/$/, '')` |
| [frontend/package.json:9](../frontend/package.json#L9) | 改 | 新增 `build:ui` = `tsc -b && vite build --mode design_ui --outDir dist-ui` |
| [frontend/.gitignore](../frontend/.gitignore)、[.dockerignore](../frontend/.dockerignore) | 改 | 忽略 `dist-ui`（不进 git；也不进镜像构建上下文，只经 compose 挂载） |
| [docker-compose-ui.yml](../docker-compose-ui.yml) | **新增** | 单服务栈 `design-agent-ui`：`design-ui-frontend`（复用 `design-agent-frontend:latest`），挂 `dist-ui`，`5176:80`，`external: true` 加入主栈网络 |
| [nginx/gateway.conf](../nginx/gateway.conf) | 改 | 新增 `upstream design_ui_frontend`（`host.docker.internal:5176`）与 `location /design_ui/`，与主入口逐行一致（含 WS 升级与 86400s 超时） |
| [README.md](../README.md) | 改 | 架构图、仓库结构、端口表、快速开始新增「5. UI 服务独立入口」 |

### 三处实现细节（与 §4.3 草稿的差异）

1. **`base` 用 `--mode` 而不是 `process.env`**。`vite.config.ts` 由 `tsconfig.node.json` 单独编译
   （`tsc -b`），而 `devDependencies` 里没有 `@types/node` —— `process.env` 的类型只能靠 `@types/ws`
   传递依赖里的 `@types/node`，不可验证。`mode` 是 `defineConfig` 回调自带的类型化入参，零依赖。
   新增第三个入口 = 表里加一行 + 加一条 `build:<name>` 脚本。
2. **`constants.ts` 读 `BASE_URL` 而不是读 `VITE_BASE`**。比草稿的「两个常量都读同一个 env」更稳：
   `BASE_URL` 恒等于 `base`，不存在两个来源不同步的可能。
3. **`CORS_ORIGINS` 无需改动**（理由见 §4.3）。

### 待执行（本机无构建环境，均需在服务器/有 node 的机器上跑）

```bash
# 1) 产出 UI 入口产物（本机无 frontend/node_modules，无法执行）
cd frontend && npm ci && npm run build:ui          # 期望产出 frontend/dist-ui/

# 2) 校验 compose 语法（本机无 pyyaml/docker，未能机械校验）
docker compose -f docker-compose-ui.yml config

# 3) 上线 + 验证：见 §8.1
```

### 仍未处理（不在本次范围内）

- **`PortBindings` 与无鉴权 `/ws`**（§7）：本次未动。[README.md](../README.md) 端口表那句「不对外发布」
  与实际行为不符，需要你决定改代码还是改文档。
- **`SessionType` 存量行**（§8.3）：那条 `SELECT session_type, count(*)` 仍需在服务器上跑。

---

## 实施记录②（2026-09-23）：最终形态 —— 独立工程 `design-ui-frontend/`

> 记录①的做法（同一份源码构建两次、产物挂载进「复用的镜像」）**已被否决**：
> 要的是「把前端拆分出来、有自己的 docker」的独立前端，不是一个挂载目录。
> ①提到的 `docker-compose-ui.yml`、`frontend/dist-ui`、`build:ui` 模式表**均已删除**，
> 本节的描述才是当前树上的事实。

### 形态

`design-ui-frontend/` 是**自洽的独立前端工程**，不依赖平台仓库的任何后端代码：

| 项 | 值 |
|---|---|
| 源码 | `design-ui-frontend/`（自 `frontend/` 整体复制，此后独立演进） |
| 入口前缀 | `/design_ui/`（vite `base` 常量，单入口，**无 mode 表**） |
| 镜像 | `design-agent-ui-frontend:latest`（自带 [`design-ui-frontend/Dockerfile`](../design-ui-frontend/Dockerfile)） |
| 容器 / 端口 | `design-ui-frontend` / `5176:80` |
| compose | `design-ui-frontend/docker-compose.yml`（单服务栈，`name: design-ui-frontend`，external 加入后端网络） |
| 后端坐标 | `SESSION_HOST` / `SESSION_PORT`（默认 `backend:8001`），容器内 nginx 同源反代 |

平台侧改动收敛为两处：

- [nginx/gateway.conf](../nginx/gateway.conf)：新增 `upstream design_ui_frontend`（`host.docker.internal:5176`）
  与 `location /design_ui/`，与主入口逐行一致（含 WS 升级与 86400s 超时）。**这是唯一把两个入口串起来的文件**。
- [frontend/](../frontend/)：还原为单一 `/design_agent/` 前缀（撤掉 ① 的 mode 表与 `build:ui`），
  仅保留 `src/utils/constants.ts` 的 `API_BASE_PATH` 从 `BASE_URL` 派生这一处改进。

`frontend/` 与 `design-ui-frontend/` **自拆分起各自演进，不再自动同步**。
路径解析与容器池仍是记录①里说的那套（第二个入口不新增池容器、共用同一批 `oh-pool-*`）。

### 本机实跑过的（node v20.20.2 / npm 10.8.2）

| 验证 | 结果 |
|---|---|
| `design-ui-frontend`：`npm ci` → `npm run build`（`tsc -b` 全量类型检查 + vite build） | 通过，产出 `dist/` 11 个文件 |
| 产物前缀污染 | `dist` 里 `/design_agent` **0** 处、`/design_ui` **9** 处 |
| `dist/index.html` 实际注入 | `src="/design_ui/assets/index-*.js"`、`/design_ui/GuipAPI.xc2.js`、`/design_ui/favicon.svg` |
| `frontend`：还原后重建 | 通过；产物里 `/design_ui` **0** 处（主入口未被污染） |
| 三个 compose 的 YAML 解析（`ruby -E UTF-8 -ryaml`） | 全部 OK |
| 交付包 `design-ui-frontend-2026-09-23.tar.gz` | 524K / 130 文件；解包后 `diff -r` 逐字节一致；无 `._*` / `.DS_Store` |

### docker 侧验证（2026-09-23 补齐）

本机 Docker Desktop 起初**没启动**（CLI 在、daemon 没起，socket 不存在），启动后补齐了
镜像侧验证：

| 验证 | 结果 |
|---|---|
| `docker build --platform linux/amd64 -t design-agent-ui-frontend:latest .` | 成功（基础镜像经 daocloud 镜像源拉取 —— Docker Hub 在本机不可达） |
| 首版交付镜像的架构 | ❌ **错**：在 Apple Silicon 上构建时未指定 `--platform`，产出 arm64；服务器（amd64）报 `The requested image's platform (linux/arm64) does not match the detected host platform (linux/amd64/v4)`。已重建为 amd64 并复验 |
| 重建后冒烟（本机 `--platform linux/amd64` 模拟运行） | 容器内 `uname -m` = `x86_64`；`GET /` → 200；`/design_ui/` 前缀正确；上游 `server backend:8001;` |
| 容器启动（`--add-host backend:127.0.0.1` 伪造后端名） | entrypoint 渲染模板 → `nginx -t` 通过 → worker 起来 |
| 容器内渲染出的上游 | `server backend:8001;`（与 `SESSION_HOST`/`SESSION_PORT` 一致） |
| 静态资源 | `GET /` → 200；`GET /assets/index-*.js` → 200 |
| `index.html` 前缀 | `src="/design_ui/assets/..."`、`/design_ui/GuipAPI.xc2.js` |
| `/healthz` | 502 —— 该测试里没有后端，502 恰好证明反代已接线 |
| 安全头 | CSP / X-Frame-Options / X-Content-Type-Options 均在 |
| 镜像导出 + `docker load` 往返 | `--provenance=false --sbom=false` 构建，28M tar；删掉本地镜像后重新载入并跑通 |

**离线结论**：服务器无外网 → `apk add` 跑不了 → **服务器上无法构建**。交付物是
`design-ui-frontend/design-agent-ui-frontend-image-2026-09-23.tar.gz`（28M，**amd64**），
服务器 `docker load` 即用。**交付前务必确认架构**：
`docker image inspect design-agent-ui-frontend:latest --format '{{.Os}}/{{.Architecture}}'`
必须是 `linux/amd64`。

### 仍未验证

真实后端联调：浏览器打开 `/design_ui/`、WS 流式对话、会话创建 —— 需要平台栈在运行。

### 仍未处理（与本次拆分无关）

- `PortBindings` 与无鉴权 `/ws`（§7）：未动。README 端口表「不对外发布」与实际行为不符的问题依旧。
- `SessionType` 存量行（§8.3）：`SELECT session_type, count(*) FROM conversations GROUP BY session_type;`
  仍需在服务器上跑一次。
