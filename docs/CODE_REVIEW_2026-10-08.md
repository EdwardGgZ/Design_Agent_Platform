# Design Agent Platform 代码审查报告（2026-10-08）

> 状态：**只读分析，未修改任何代码**。
> 基线：当前 HEAD `1d017ef`（工作树干净）。
> 方法：按 superpowers `requesting-code-review` 流程执行 —— 主代理先分四轮静态走查
> （后端核心/安全/路由 → 池/存储/统计 → 两个前端 → 部署配置），随后派发 **CodeReview 子代理**
> 做独立交叉复核；子代理的每条新发现均已回读当前源码逐条取证后并入本报告。
> 范围：`backend/app`、`frontend/src`、`design-ui-frontend/src`、根目录部署文件。
> **不含** `OpenHarness/`（独立上游项目）、`skills/`（Markdown 技能内容）。
> 历史对照：核对 `backend/docs/BACKEND_CODE_REVIEW_2026-09-02.md` 与 `...-09-03.md`，
> 其中多数条目已在后续提交修复（见「与历史评审的对照」）。

---

## 亮点

- **池调度与容器生命周期成熟**：槽位状态机锁内原子认领；激活/停用失败**重建容器而非退回 IDLE**，
  杜绝跨会话残留串扰（`pool/manager.py:550-578`、`:624-634`）；池容器 `Init=True`(tini) + `ShmSize=1GB`
  + 源码**只读**挂载（`:366-378`）。
- **并发写入原子化**：准入单语句 check-and-claim；日活埋点 `条件 UPDATE + on_conflict_do_nothing`
  一条语句完成，无读-改-写竞态、并发不漏计不重计（`pool/admission.py`、`stats/recorder.py:47-93`）。
- **WS 生命周期到位**：后端把轮次流式转发放独立 task、主循环继续读 approve/interrupt 帧
  （`routers/ws.py:554-560`）、`_consume_turn` 自建 DB 会话避免 RUNNING 行残留（`:121-131`）；
  前端 `WebSocketClient.ts` 有 BFCache 探测（且刻意不包装 onmessage 以免闭包叠层泄漏，`:188-239`）、
  `useWebSocket.ts` 三个 window/document 监听器与 cleanup 一一对应（`:604-623`），未发现定时器/监听器泄漏。
- **产物 XSS 的“身份面”已收口**：`frontend/src/store/authStore.ts:94-146` 身份纯内存化并清除历史
  localStorage 键——产物脚本拿不到“身份存储”这一最敏感面（但见 Important-5 的其余同源面）。
- **历史安全条目已落地**：tar 统一 `safe_extractall`（`core/document_parser.py:116-139`）、
  池控制面 `_SAFE_ID_RE` 白名单（`pool/agent.py:89`、`:819-824`）、需求文档同步持锁写前复核会话
  （`pool/agent.py:1015-1045`）、`/stats/all` 管理员门槛（`saved_artifacts.py:53-61`）、
  收藏键 basename 清洗（`core/artifacts.py:54-65`）、`local` 存储键 `_safe_key`（`storage/local.py:14-24`）、
  DB 连接池自愈 `pool_pre_ping`/`pool_recycle`（`db/engine.py:26-27`）。
- **两个前端核心链路零漂移**：`ws/`、`store/conversationStore.ts`、`components/Artifact/` 逐字节一致
  （仅入口前缀注释与 frontend 独有 person-scene 视图不同），显著降低双前端行为分叉风险。

---

## 问题

### Critical（必须修复）

1. **活动配置 `.env` 的 `MODELS` 是非法 JSON，后端启动即崩**
   - 位置：`.env:23`；`config.py:233-241`、`:365`；`docker-compose.yml:95`
   - 现状：数组首元素缺 `{` —— `MODELS=["name":"...","base_url":"...","api_key":"..."}]`。
     已用 `python3 json.loads` 复现 `JSONDecodeError: Expecting ',' delimiter: line 1 column 8`。
   - 影响：compose 以 `'MODELS=${MODELS:-[]}'` 原样注入容器 env；`list[ModelEntry]` 复杂字段会先
     `json.loads`（早于 `_empty_models_env`，且校验器只兜空串）→ 抛 `SettingsError` →
     模块导入期 `settings = Settings()` 崩溃 → uvicorn 起不来、backend 容器崩溃循环。
   - 修复：补回 `{`；并让 `models` 校验对「非空但非法 JSON」fail-fast 打印可读错误（或安全回落 `[]` 并 log.error）。

2. **身份完全由客户端自报、无任何服务端校验，且交付的 `gateway.conf` 不覆盖该头 → 跨用户越权**
   - 位置：`deps.py:47-60`、`main.py:148-158`、`security.py:3-4`、`nginx/gateway.conf:68-94`
   - 现状：`login_name` 取自 `X-User-Login-Name` 头（GET 缺失时回退 `?user_login=`，`deps.py:54-55`），
     全仓无签名/会话校验（代码注释自述）。所有归属校验（`sessions.py:202-215`、`saved_artifacts.py` 多处）
     仅拿这个**自报值**与 DB 比对。仓库自带的 `gateway.conf` 只透传 `Host/X-Real-IP/XFF`，**未**
     `proxy_set_header X-User-Login-Name` 覆盖，客户端头原样抵达后端；WS 走 `?user_login=` 同理。
   - 影响：任何用户改一个请求头即可列出/读取/下载/删除**他人**会话、轮次全文与产物，并绕过 `/stats/all`
     管理员门槛（`?user_login=<管理员>`）读全站产量。根因是身份信任边界只存在于注释。
   - 修复：可信反代/SSO **先清空再注入**身份头；后端加内网信任闸门（仅接受来自 `trusted_proxy_cidrs` +
     共享密钥的头身份，否则 401）；移除 GET 的 `?user_login=` 回退（产物等浏览器导航 URL 改短时签名预签名）。

3. **池容器 WS 端口发布到宿主 `0.0.0.0`，而 Pool Agent 全无鉴权**
   - 位置：`pool/manager.py:401-406`；`pool/agent.py` 控制面/`websockets.serve`（无 token/origin 校验）
   - 现状：`PortBindings[ws_port] = [{"HostPort": ...}]` 未限定 `HostIp` → Docker 绑 `0.0.0.0`；
     而 backend 实际经容器名访问：`ws://{container_name}:{ws_port}/ws`（`manager.py:101`）、
     `http://{container_name}:{control_port}`（`:94`），宿主发布**完全多余**。
   - 影响：能路由到宿主的任意人可直连 `9200+i`，在池容器内以 `full_auto`（`Dockerfile:221`）驱动 oh 进程
     执行任意命令、读容器 env 里的 MinIO 凭据与全量网关 key（见 Important-6/7），并触碰该槽位残留会话工作区。
   - 修复：`HostConfig["PortBindings"] = {}`（同网络按容器名访问即可）；确需调试则绑 `HostIp=127.0.0.1`；
     给控制/桥端口加启动时下发的共享 token + `Origin` 校验。

4. **产物裁剪把“从未产出产物的轮次”写成非空 JSON 存根 → 成果数被虚增 —— ✅ 已修复（改用 filename 键口径，无需数据迁移，容器内已验证）**
   - 位置：`session/supervisor.py:1110-1143`；口径基准见 `db/models.py:196-197`
   - 现状：`ConversationTurn.artifacts` 是 JSON 列且 `none_as_null=False`，未产物的轮次落库为 **JSON `null`**
     （非 SQL NULL），因此筛选谓词 `artifacts.is_not(None)`（`:1115`，等价 `IS NOT NULL`）会把它们一并选中；
     循环里 `art = t.artifacts or {}` → `{}`、无 key，随后 `t.artifacts = {**art, "storage_key": None}`（`:1143`）
     把这些轮改写成**非空 JSON** `{"storage_key": null}`。此后 `json_typeof(artifacts) != 'null'` 恒真，
     连正确口径的 `stats/aggregator.py` 也无法排除；`latest = max(turn_index)`（`:1123`）裁剪基准同时被污染。
     `retain_artifact_turns` 为 10/10/1，任何多轮会话必然触发。
   - 影响：直接违反仓库自述的权威语义与固化测试期望（“JSON null 行 MUST NOT 计数”）；成果数逐轮虚增，
     **且历史数据里“真裁剪轮”与“从未产出轮”此后无法区分** —— 修代码不解决问题，还需数据迁移。
   - 修复：谓词改 `func.json_typeof(ConversationTurn.artifacts) != "null"`；循环内
     `if not art or not art.get("storage_key"): continue`（只裁剪真正有 storage_key 的轮，不给别的轮写存根）；
     一次性把仅含 `{storage_key: null}` 的行 UPDATE 回 SQL NULL。
   - ✅ **修复落地（2026-10-08）**：未采用「回填 + json_typeof」，而是把「有产物」判据收敛到单一来源
     `app/stats/queries.py::has_artifact_clause()` —— `ConversationTurn.artifacts["filename"].isnot(None)`
     （PG 渲染 `artifacts -> 'filename' IS NOT NULL`）。依据：真正产出过的轮 `supervisor._register_artifacts`
     必写 `filename`；纯聊天轮（JSON null）与历史脏存根 `{storage_key:null}` 都没有该键 → **自动被排除，无需改库**。
     同时替换了 `aggregator`(2)、`saved_artifacts`(5)、`sessions`(1)、`supervisor`(2) 共 10 处谓词，并给
     `_prune_artifact_turns` 加 `if not key: continue` 护栏，从源头停止制造脏存根。
   - ✅ **容器内验证**：既有镜像 `design-agent-platform:latest` + 挂载宿主改动代码，造「1 行 html 真成果 + 纯聊天轮 +
     脏存根」三行，成果数三口径：新判据=1 / 旧 `is_not(None)`=3 / `json_typeof!=null`=2，符合预期。
   - ⚠️ 修正一处认知：本仓 SQLAlchemy 版本的**通用 `JSON` 比较器不提供 `.has_key()`**（会 `AttributeError`），
     故用 `->` 取键 + `IS NOT NULL` 等价实现。

### Important（应当修复）

5. **同源 HTML 产物在 `allow-scripts allow-same-origin` 的 iframe 中执行，产物响应无 CSP/sandbox**
   - 位置：`frontend/src/components/Artifact/HtmlPreview.tsx:636-653`（`design-ui-frontend` 同款）、
     `frontend/src/modules/space/HtmlThumb.tsx:36`；产物经 `frontend/nginx.conf.template:96-104` 的 `/v1`
     同源反代返回，`/v1` CSP 仅 `frame-ancestors 'self'`
   - 现状：`?mode=stream` 以 `text/html` + `inline` 同源返回、响应无 `Content-Security-Policy`/`sandbox`；
     iframe 给 `allow-scripts allow-same-origin` —— 对同一 origin 承载的文档该组合格**不提供隔离**；
     自适应高度刻意依赖同源可读 `contentDocument`（`HtmlPreview.tsx:380` 注释）是根因。
   - 影响：产物是 LLM 生成内容（可被上传文档经提示注入间接影响），其脚本可在主站源域读 `window.parent` DOM、
     伪造交互、以同源发起 `/v1` 请求（虽身份已内存化，仍可劫持当前会话页面）。
   - 修复：产物迁**独立 origin**（无 cookie 子域）后保留 `allow-scripts`、去掉 `allow-same-origin`；
     短期缓解：`stream_artifact_response` 对 `mode=stream` 的 HTML/SVG 加 `Content-Security-Policy: sandbox ...`，
     高度自适应改由产物内 `postMessage` 上报。

6. **`extra_args` 白名单含 `--base-url/--api-key/--system-prompt`，池侧仅在注册表可解析时才剥离 → 平台网关密钥可被外泄**
   - 位置：`security.py:18-33`、`schemas.py:41-57`（校验入口）、`pool/agent.py:262-286`、`session/supervisor.py:591-597`
   - 现状：`--base-url`/`--api-key`/`--api-format`/`--system-prompt` 均在 `_ALLOWED_ARGS` 且经 `vet_extra_args`
     放行合并进 oh 启动参数，**与 `security.py:16-17` “始终服务端注入” 注释矛盾**。agent 先注入平台 `--api-key`（`:262-264`），
     仅 `_parse_model_gateways()` 非空时才 `_strip_gateway_args`（`:277-286`）——注册表未配/解析失败（如本 Critical-1）时
     用户参数追加在后、CLI 后者胜出 → 请求打到外部主机而 key 仍是平台的；`_apply_model_gateway` 的“已有则不注入”
     （`supervisor.py:591-597`）同样把决定权交给客户端值。
   - 影响：`Authorization: Bearer <平台 key>` 被送到用户指定主机（盗用/烧钱厂商 key）；`--system-prompt` 可覆盖基础提示词
     削弱 `tool-call-guard`/`security-notice` 护栏。
   - 修复：`_ALLOWED_ARGS` 移除 `--base-url/--api-url/--api-key/--api-format/--system-prompt/--append-system-prompt`；
     `agent.py` 无条件 `_strip_gateway_args`（不因注册表为空放行）；模型选择只传名称并校验属于 `effective_models`。

7. **全量模型网关 api_key 下发进每一个池容器 env**
   - 位置：`pool/manager.py:328-330`；`config.py:354-362`（`model_gateways_payload` 含全部条目 + api_key）
   - 现状：`MODEL_GATEWAYS` 注入所有池容器；容器内 oh 以 root+`full_auto` 运行、可执行任意命令，
     `/proc/1/environ`、`docker inspect`、`credentials.json` 均可读到**所有** provider 的 key。
   - 影响：任一用户会话即可拿到平台全部模型供应商 key（当前 `.env` 即两家不同 provider），最小权限被绕过。
   - 修复：只下发本会话所选模型那一条（`get_model(name)`）；其余留 backend；或改短时效凭据代理/per-session 虚拟 key。

8. **`personal/saved/site` 三处统计与 `/v1/stats/*` 口径互相矛盾（同一 `artifacts.is_not(None)` 误用）**
   - 位置：`routers/saved_artifacts.py:305`、`:342`、`:389`、`:412`、`:461`（均用 `is_not(None)`），
     对照 `stats/aggregator.py:229`、`:340`（用 `json_typeof != 'null'`）
   - 现状：JSON `null` 行满足 `IS NOT NULL` → 从未产出产物的轮次被计入“完成数/作品数/收藏徽章/全站产量”，
     与 aggregator 口径得出两个数；叠加 Critical-4 后误差逐轮放大。
   - 影响：个人空间展示、管理员报表、运营口径同时偏高且与 stats 页对不上，会被当成数据错误上报。
   - 修复：5 处统一改 `json_typeof != 'null'`；把该谓词抽成 `app/stats/queries.py::has_artifact()` 单一来源，
     加仓库级 grep 静态门禁禁止再出现 `artifacts.is_not(None)`。

9. **内层 nginx `/v1` 读超时 3600s < `TURN_TIMEOUT_SECONDS=7200` → 长轮次经 REST 兜底被 504 掐断**
   - 位置：`frontend/nginx.conf.template:115-117`、`design-ui-frontend/nginx.conf.template`（同）；`.env:71`；
     `session` REST 兜底 `sessions.py:725-741`（阻塞 `async for ... stream_turn` 到轮次完成）
   - 现状：WS 断线走 `POST /v1/sessions/{sid}/turns` 阻塞至完成、前端 `timeout:false`；后端轮次超时放宽到 7200s，
     但最短一跳 `/v1` `proxy_read_timeout 3600s`（网关层 86400s 无用）。>3600s 的轮次会在整 1 小时被 504。
   - 影响：`.env` 注释正是“设计轮次常超 15 分钟才放宽到 120 分钟”，但放宽在应用层、限制在反代层，长任务被误杀、
     busy/槽位与前端不一致。
   - 修复：`proxy_read/send_timeout` 取 `TURN_TIMEOUT_SECONDS + 缓冲`，由 compose 以 `${TURN_TIMEOUT_SECONDS}`
     envsubst 渲染进模板，做单一来源。

10. **compose 内部 MinIO/S3 默认密钥三套互相矛盾**
    - 位置：`docker-compose.yml:42-43`（minio `dap123456`）vs `:124-125`/`:132-133`（backend `123456`）；
      `pool/manager.py:303-304`、`pool/agent.py:50-51`（回退 `minioadmin`）
    - 影响：脱离 `.env` 的全新部署会以 `123456`/`minioadmin` 访问密码为 `dap123456` 的 MinIO → 会话存档
      （唯一权威源）/产物读写全线认证失败，表象却是“会话打不开”，排查成本极高。当前 `.env` 有值掩盖了问题。
    - 修复：compose 去掉 `:-` 默认（`MINIO_SECRET_KEY=${MINIO_SECRET_KEY:?必须设置}`）强制 fail-fast；
      backend/pool 回退改为启动 `raise`，不再回落弱默认。

11. **存储删除全链路静默吞异常，"已删"与"实际残留"无法区分**
    - 位置：`storage/s3.py:121-135`（`delete`/`delete_prefix` 整体 `except Exception: pass`）
    - 影响：用户删会话后对象可能仍在桶里（隐私/合规）；网络/权限故障长期累积垃圾对象；收藏桶不设 ILM，
      残留无人知晓；并掩盖 Critical-4 类“元数据说删了、对象还在”的不一致。
    - 修复：失败至少 `log.warning` + Prometheus counter（`delete_prefix` 记录失败清单供补偿），
      调用方按计数/告警处理。

12. **backend 容器挂载 `/var/run/docker.sock`**
    - 位置：`docker-compose.yml:155-156`
    - 影响：容器内任意代码执行 → 宿主 root（backend 是外部输入密度最高的服务：解析上传文档、执行 tar 解压、
      spawn 子进程），一旦绕过代价是整个宿主（含 `./data/postgres`、`./data/minio` 与其他池容器）。
    - 修复：改 docker-socket-proxy，仅放行 containers create/start/stop/delete + exec + networks 子集，
      `DOCKER_HOST=http://socket-proxy:2375`；并给池容器补 `no-new-privileges`/`cap_drop=ALL`/`read_only`+tmpfs。

### Minor（可以改进）

13. **CORS `allow_methods` 缺 PATCH**：`main.py:138` 只列 `GET/POST/DELETE/OPTIONS`，但存在 `PATCH /sessions/{sid}`
    重命名（`sessions.py:484`、前端 `api/sessions.ts:76-81`）。当前同源反代不受影响，跨域直连时预检失败。补 PATCH。
14. **`vet_extra_args` 假设严格「旗标/取值」交替**（`security.py:44-54`）：布尔旗标 `--verbose/--debug` 与带值参数
    混排时校验语义不稳定（会把后续旗标当成取值而报错）。
15. **无身份时产物 URL 拼成畸形串**（`frontend/src/api/sessions.ts:146-156`、`:188-190`）：`artifactUrl` 无 login 时
    不带 `?`，`...&mode=stream` 变 `/artifact&mode=stream`。统一用 `URLSearchParams`。
16. **池 `release()` 越界直接索引**（`manager.py:580-582`）：`self._slots[slot_index]` 越界抛 IndexError 而非可读错误。
17. **事件循环内同步 I/O**：`_register_artifacts` 在 async 路径同步调用 `locate_output_file`（`core/artifacts.py:134-139`
    全树 `rglob`），而 pool 侧同类调用是 `to_thread`（`agent.py:1098-1109`）——两处不一致，慢盘/大工作区阻塞事件循环；
    软删循环内同步 S3 删除同理（`sessions.py:531-538`）。
18. **统计 `/overview` N+1**（`stats.py:136-149`，循环内每模块各 2 次查询）+ `active_users`/`actual_users` 把
    `SELECT DISTINCT login_name` 拉回 Python `len(set())`（`aggregator.py:126`、`:143`）；可单条 `GROUP BY` 一次出。
19. **`SessionStore()` 每请求重建并探活/写 ILM**（`store/session.py:97`）：每存档/恢复请求多两次 MinIO 往返。进程内缓存就绪态。
20. **统计归日与每日配额日界不一致**：`aggregator.py:51`（UTC+8）vs `sessions.py:396-398`（`datetime.now(timezone.utc).date()`）→ 差 8 小时。
21. **`/v1` 整段 `access_log off`**（`frontend/nginx.conf.template:105-106`）使全部 REST+WS 失去审计；理由注释（防 WS URL
    api_key 进日志）已过时（现为 `user_login`）。改保留日志并对 query 脱敏 —— 与 Critical-2 叠加后尤其需要取证痕迹。
22. **网关 `Connection "upgrade"` 无条件设置**（`gateway.conf:71-72`、`:87-88`）：未用前端模板已有的
    `map $http_upgrade $connection_upgrade`，非 WS 请求也被塞 upgrade 头；两处不一致。
23. **`/metrics` 无鉴权**（`observability/metrics.py:95-98`、`main.py:150-151`）：当前未被反代暴露故外部不可达，
    但 backend 被直连（临时 `-p` 映射等）即泄漏池规模/错误码/用户量级。
24. **`adapter.stop()` 吞掉全部异常**（`core/adapter.py:134-141`）：进程未正常退出/信号失败无痕迹；`log.debug/warning` 后继续。
25. **镜像构建可复现性差**：`Dockerfile:25` `uv:latest` 未锁版本、`:113-120` `whisper.cpp` 无 tag pin；
    `COPY models/`（`:191`）、`COPY docker/chrome/*.zip`（`:197`）依赖 gitignore 的本地目录，当前工作树不存在
    → 新克隆直接 build 会失败。另 `Dockerfile:57` 注释残留他人路径 `/home/zhenggong/OpenHarness`。
26. **无 Alembic 幂等建表在并发启动竞态**（`db/init.py:35-76`，含 `ALTER TYPE ADD VALUE`）：compose 为 `--workers 1`
    单副本风险低；副本 >1 时后启动者可能带半初始化 schema。建议 advisory lock 或引入 Alembic。
27. **数值配置普遍缺范围校验**（`config.py` 各 int 字段无 `Field(ge/gt)`，历史 P2-23 仍在）：负值/0 到运行期才暴露。

---

## 与历史评审的对照（`BACKEND_CODE_REVIEW_2026-09-03.md`）

- **已修复**：1.1 drawio 产物键（`core/artifacts.py:40`）、1.2 `str(Enum)`→`.value`（`db/models.py:237-245`）、
  1.3 收藏读取入口 + 独立桶、4.5 `/stats/all` 管理员门槛、4.6 收藏键清洗、`local` 存储键校验、
  tar Zip-Slip（4 处 `safe_extractall`）、`session_id`/`tenant_id` 白名单、需求文档同步持锁复核、
  `db/engine.py` 连接池自愈、产物 Range 流式句柄/连接及时 close、`interrupt` 帧补齐（`ws.py:581-592`）。
- **仍存在**：统计 N+1（Minor-18）、时区日界不一致（Minor-20）、async 内同步 I/O（Important/Minor-6/17）、
  数值配置无校验（Minor-27）、`init_db` 无并发锁（Minor-26）。
- **本轮新增（历史未覆盖）**：`.env` JSON 损坏（C1）、身份头信任边界缺失 + gateway 不覆盖（C2）、
  池 WS 端口无鉴权发布宿主（C3）、产物裁剪污染成果数（C4）、同源产物沙箱失效（I5）、
  `extra_args` 网关参数放行（I6）、全量网关 key 下发每容器（I7）、统计谓词 `is_not(None)` 与 `json_typeof` 冲突（I8）、
  nginx 读超时 < 轮次超时（I9）、compose 三套 MinIO 默认密钥（I10）、静默删除（I11）。

---

## 建议

1. **成果数口径收敛为单一谓词**：新增 `app/stats/queries.py::has_artifact_clause()`（内含 `json_typeof` 语义），
   全局禁用 `ConversationTurn.artifacts.is_not(None)`，加仓库级 grep 静态门禁；Critical-4 的清理迁移 SQL 与门禁同 PR 落地。
2. **身份信任边界文档 + 代码双保险**：`deps.py` 显式判定“仅信任来自 `trusted_proxy_cidrs` 的头身份”，
   启动检测“无 CIDR 配置 + 绑 0.0.0.0”时告警/拒启；`gateway.conf` 强制清空并注入身份头。
3. **池容器最小权限清单化**：集中加 `no-new-privileges`/`cap_drop=ALL`/`read_only`+tmpfs、按会话下发**单个**网关凭据、
   取消宿主端口发布（C3/I7/I12 做成一组默认值）。
4. **超时口径单一来源**：`TURN_TIMEOUT_SECONDS` 同时驱动 nginx 模板（envsubst）与前端 ky 超时，杜绝 I9 类“最紧木桶”漂移。
5. **补回归用例（后端测试须在既有 docker 环境内跑，遵循项目测试规则）**：`vet_extra_args` 危险参数拒绝、
   GET 身份越权、成果数 `json_typeof` 口径（含 stub 行不计数）、产物 iframe sandbox/CSP 不泄漏 `window.parent`。

---

## 结论

**当前代码不宜继续叠加新功能，应先修 Critical。**

**理由：** 后端池/WS/存储的架构底子扎实，但存在四条交付阻断级问题 —— ① 活动 `.env` 的 `MODELS` 非法 JSON 使
后端启动即崩（C1）；② 身份完全客户端自报且交付网关不覆盖该头，可越权读全部用户数据（C2）；③ 池 WS 端口无鉴权
发布到宿主 `0.0.0.0`，任意人可进容器 `full_auto` 执行命令（C3）；④ 产物裁剪正**不可逆地**污染成果数事实基础（C4）。
这些多为“配置修正 + 边界收口 + 谓词纠正”级别、定位明确。修完 C1–C4 与 I5–I10 后即可放心迭代；
Minor 项按建议排期跟进。

---

## 附：漏审说明（结论不覆盖以下部分）

- backend：`session/recovery_context.py:200-465`、`schemas.py:120-502`、`plugins/*/router.py`、
  `plugins/workspace_guard.py`、`observability/logging.py`/`tracing.py`、`storage/base.py`、`session/errors.py` 未逐行精读；
  `backend/tests` 仅作语义证据查阅。
- frontend：`store/conversationStore.ts`（883 行）、`modules/.../ModuleWorkspacePage.tsx`（941 行）仅经 diff 确认两前端一致、
  未逐行；`modules/space/*`、`components/Chat/*` 仅抽查监听器/定时器清理。
- design-ui-frontend：以 `diff -rq`/`diff -u` 与 frontend 比对（除 `nginx.conf.template`、`docker-entrypoint.sh`、`Dockerfile`）。
- `OpenHarness/`、`skills/`、`docs/`、`data/` 按范围跳过。
