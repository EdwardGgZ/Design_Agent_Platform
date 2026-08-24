# hyperframes（文本生成视频）后端产物推送机制核实报告

> 本文档针对 `backend/app/plugins/hyperframes` 及其依赖的产物推送链路做代码级核实，
> 供后续在 hyperframes 上"增加/修改功能"时参考。
> 阅读对象：后端开发者。核实基线：当前 `wmd` 分支源码。

---

## 0. 结论速览

| 问题 | 核实结论 |
|---|---|
| ① MP4 如何推送到前端？ | 每轮对话结束（`line_complete`）后定位产物 → 存对象存储 → 注册 `TurnArtifact` → `turn_complete` 帧带 `has_artifact` → 前端经 `?mode=stream` 直链拉取渲染。MP4 的"任意子目录"由 `locate_output_file` 的 `rglob` 全目录递归 + mtime 兜底解决。 |
| ② 整个工作目录打包上传 MinIO？ | **时机确认正确**：在**会话停用/归还容器时**（`/deactivate` → `_save_to_minio`），非每轮对话结束。hyperframes 的 `HyperframesArchiver` 已**对齐 frontend 全工作目录打包**为 `project.tar.gz`（旧 `videos.zip` 不再读取恢复，见 §3）。 |
| ③ 推送时机？ | 确认：当前轮次对话结束后（`line_complete`）执行 `_register_artifacts`；产物定位兜底逻辑确实按 **mtime 取最新** MP4（`core/artifacts.py`）。崩溃时也会先注册再收敛 COLD（H6）。 |
| ④ 与其它 skill 共用/独有？ | 会话生命周期、轮次协议、产物注册、预暖池全部**共用**；与 frontend 的差异见 §5.2；hyperframes 独有的是提示词、产物保留 **1** 轮、`video-workspace` 模块、视频模块 REST 路由占位（见 §5.3）。 |

---

## 1. 背景：三 skill 统一架构

`backend/app/plugins/` 下三个技能（`frontend` / `drawio` / `hyperframes`）共享**同一套会话引擎**（`app/session/supervisor.py`）、**同一套预暖池**（`app/pool/`）、**同一套产物注册机制**（`supervisor._register_artifacts`）。三者通过 `app/plugins/registry.py` 的 `SkillConfig` 差异化：

- `workspace_base_name`：`design-workspace` / `drawio-workspace` / **`video-workspace`**（工作区目录与 MinIO key 均按模块分层）
- `retain_artifact_turns`：页面/流程图 **10** 轮，**视频仅 1 轮**（体积大，只留当前轮）
- `depends_on`：三者均为空（hyperframes 已移除对 `pptx-to-html` 的依赖）
- 归档器 `ArchiverProtocol`：`FrontendArchiver`（全工程 tar.gz）/ `DrawioArchiver`（仅图表）/ **`HyperframesArchiver`（全工程 tar.gz，对齐 frontend）**

会话类型常量：`design-taste-frontend` / `drawio-skill` / **`hyperframes`**。

---

## 2. ① MP4 → 前端：产物定位与推送链路

### 2.1 触发时机（本轮对话结束后）

`app/session/supervisor.py::stream_turn` 收到 oh 的 `line_complete` 事件（本轮输出结束）时：

```python
if event.type == "line_complete":
    has_artifact = await self._finalize_turn(live, turn, db, TurnStatus.COMPLETED, None)
    yield {"type": "turn_complete", "turn_index": turn_index, "has_artifact": has_artifact}
```

`_finalize_turn` → `_register_artifacts`（`COMPLETED / INTERRUPTED / FAILED` 都会尝试注册，崩溃在文件写入之后也保留产物，即 H6）。

### 2.2 产物定位（任意子目录 + mtime）

核心函数 `app/core/artifacts.py::locate_output_file`：

1. **优先**：从本轮 `stdout` 文本中用正则匹配输出标记（`**输出文件**` / `**Output**` / `Output file` 后跟 `` `xxx.mp4` ``）。
2. **兜底（关键）**：对工作区 `ws_resolved.rglob(f"*.{ext}")` **递归扫全目录**，按 `st_mtime` 降序取**最新**文件。

```python
matches = sorted(
    (p for g in globs for p in ws_resolved.rglob(g)),   # 递归整个工作目录
    key=lambda p: p.stat().st_mtime, reverse=True,       # 取修改时间最新
)
if matches:
    return matches[0]
```

这就是"MP4 可能在工作目录任意子文件夹"的答案——**不假设固定路径，递归扫描 + mtime 兜底**。扩展名由 `artifact_exts(session_type)` 决定：`SESSION_ARTIFACT_EXTS` 仅注册了 `frontend→html`、`drawio→svg/png`，**未注册的类型（含 hyperframes）默认 `("mp4",)`**。

`probe_output` 用 `ffprobe` 提取时长/分辨率/帧率，存入 `TurnArtifact` 元数据列（前端播放器可显示）。

### 2.3 两条取数路径（warm_pool 默认 vs process）

- **warm_pool（默认 `SESSION_RUNTIME=warm_pool`）**：产物落在池容器命名卷，后端工作区为空。`_register_artifacts` 检测 `live.process._slot` 非空 → 调 `_pull_artifact_from_pod`：

  ```
  POST {slot.control_url}/artifacts/upload
  body: { session_id: <derive 快照 id>, stdout: <本轮 stdout> }
  ```

  容器内 `pool/agent.py::upload_artifact` 用同一 `locate_output_file` 在 `WORKSPACE_ROOT/video-workspace/{sid}` 定位 → `probe_output` → 回传**二进制 + `X-Arti-*` 头**（filename / size / duration / resolution / fps）。后端写临时文件。

- **process 模式**：后端本地 `locate_output_file(stdout_blob, live.cwd, exts)` → `probe_output_async`。逻辑完全一致。

### 2.4 落库与存储

```python
key = f"{module}/{live.sid}/{turn.turn_index}/{art_name}"   # module = video-workspace
storage.save(key, src)          # storage_for_kind: local 磁盘 / minio
db.add(TurnArtifact(...))        # 含 file_size/duration/resolution/fps
```

存储抽象 `app/storage/s3.py::storage_for_kind`：`local` 时存本地磁盘，`minio` 时存对象桶。

### 2.5 前端消费

1. `turn_complete.has_artifact=true` → 前端 `ModuleWorkspacePage` 自动展开预览面板。
2. 播放器 `MediaPlayer` 用 `artifactStreamUrl(sid, turnIndex)` =
   `GET /v1/sessions/{sid}/turns/{idx}/artifact?user_login=...&mode=stream`。
   - 后端 `routers/sessions.py::download_artifact` 按扩展名给 `Content-Type: video/mp4`，`Content-Disposition: inline`，**支持 HTTP Range**（拖动进度条）。
   - 身份经 `?user_login=` 传递（`<video>` 标签无法带自定义头）。
3. 下载走直链 `<a download>`（`downloadArtifact`）。
4. 多轮产物：`ArtifactPreview` 提供轮次切换条，轮次索引来自 `artifactTurns`。
5. 前端能力声明在 `frontend/src/platform/registry.tsx`：`videoAdapter` 的 `artifactMediaType: 'video/mp4'`、`sessionType: 'hyperframes'`。

**完整链路**：

```
oh 输出 → line_complete
  → supervisor._finalize_turn
    → _register_artifacts
      → [warm_pool] POST /artifacts/upload（容器内 locate_output_file + probe_output）→ 回传字节
      → storage.save(key)                        ← MinIO/local
      → TurnArtifact 行 + turn_complete(has_artifact)
→ 前端 MediaPlayer: GET /turns/{idx}/artifact?mode=stream → video/mp4 (Range)
```

---

## 3. ② MinIO 打包：会话停用时按"技能归档策略"上传

### 3.1 时机（已确认正确）

上传 MinIO 发生在**会话停用/归还容器**时，而不是每轮对话结束：

- 池容器 `POST /deactivate` → `pool/agent.py::_save_to_minio`（正常停用）
- `POST /reset`（强制重置）也会先 `_save_to_minio` 再清工作区

每轮对话结束只做"单文件产物注册"（`_register_artifacts`，§2），**不做**整目录打包。

### 3.2 打包范围：三个 skill 各不同（frontend 才是"整工作目录"）

归档器通过 `registry.get_skill_archiver(session_type)` 按会话类型选择，各自定义 `collect_files` 的扫描范围：

| 技能 | 归档器 | `collect_files` 扫描方式 | 打包内容 | 产物名 |
|---|---|---|---|---|
| **frontend** | `FrontendArchiver` | `workspace_dir.rglob("*")` 遍历**整个工作目录** | **全部文件**，仅排除 `skip_patterns`（`node_modules/.venv/.git/__pycache__/.DS_Store` 及 `.git*` 前缀） | `project.tar.gz` |
| **drawio** | `DrawioArchiver` | 按扩展名 `rglob("*.drawio") / "*.png" / "*.svg"` | 仅这 3 类图表文件（可散落在任意子目录） | `diagrams.tar.gz` |
| **hyperframes** | `HyperframesArchiver` | `workspace_dir.rglob("*")` 遍历**整个工作目录** | **全部文件**，仅排除 `skip_patterns`（同 frontend） | `project.tar.gz` |

对应地回答"不是应该把 `sessions/{sid}` 这个打包吗？"：

- 后端每个会话的工作目录就是 `WORKSPACE_ROOT/{module}/{session_id}`（如 `WORKSPACE_ROOT/video-workspace/{derive_id}`），**`{module}/{sid}` 即用户所说的 "sessions/{sid}"**。
- **frontend 与 hyperframes 均已打包整个 `{module}/{sid}` 工作目录**（`project.tar.gz`，恢复时解压到工作区根，工作区完整还原）。
- hyperframes 的 `HyperframesArchiver` 已对齐 frontend：`collect_files` 为 `workspace_dir.rglob("*")` + `skip_patterns` + `is_file()` 过滤；`ARCHIVE_NAME="project.tar.gz"`（tar.gz 格式）。**旧 `videos.zip` 存档不再被读取恢复**（归档名/key 已变更为 `project.tar.gz`）。

### 3.3 "只有打包整个工作目录才能后续整个拉取恢复会话" —— 结论

不完全对，因为"恢复会话"依赖**两个独立机制**（详见 §3.4）：

1. **工作目录内容**（工程文件）→ 靠 `_restore_from_minio` 拉归档解压到工作区。此路要求**整目录打包**（frontend 与 hyperframes 均已满足）。
2. **oh 对话上下文（对话记忆）** → 靠 `session-state.tar.gz`（oh 快照），与打包范围**无关**。没有快照，即使整目录还原，新容器里 `oh --resume` 也会因 "Session not found" 退出。

所以对 hyperframes：**工作区工程文件可完整持久化**（整目录 `project.tar.gz`），**对话记忆也可继续**（快照恢复）；两者缺一不可。

### 3.4 上传内容（deactivate 时一次做三件事）

`_save_to_minio`（`pool/agent.py`）：

```python
archiver_cls = get_skill_archiver(session_type)          # HyperframesArchiver
files = archiver_cls.collect_files(workspace_dir, skip)  # 全工作目录文件（rglob+skip）
key = f"{prefix}/project.tar.gz"                         # {tenant}/{module}/{sid}/project.tar.gz
client.put_object(MINIO_BUCKET, key, buf, length=...)
```

- ① 技能产物存档：`{MINIO_PREFIX}/{tenant_id}/video-workspace/{session_id}/project.tar.gz`（全工作目录）
- ② 会话元数据：`.../metadata.json`
- ③ **oh 对话快照**：`.../session-state.tar.gz`（`session_storage.get_project_session_dir` 目录打 tar.gz，供 `--resume latest` 恢复对话记忆）

恢复对称：`/activate` → `_restore_from_minio`（解压归档到工作区根）+ `_restore_session_snapshot`（解压快照）。

两个恢复点**互相独立**，且快照恢复必须先于/独立于产物恢复执行：

- `_restore_from_minio`：产物存档存在时**提前 return**，若快照恢复附在其后会被短路 → 所以快照单独走 `_restore_session_snapshot`。
- `_restore_session_snapshot`：把 `session-state.tar.gz` 解压回 `get_project_session_dir(cwd)`（容器内 `~/.openharness` 按 `{cwd.name}-{sha1[:12]}` 哈希组织的目录），`_start_oh` 的 `resume=snapshot_restored` → `oh --resume latest` 恢复对话记忆。
- 快照恢复不命中时，产物即使完整，`oh` 也会因 "Session not found" 退出（无 ready 事件）。

> hyperframes 现已实现"整个工作目录打包"（对齐 frontend）：`ARCHIVE_NAME="project.tar.gz"`，`collect_files` 为 `workspace_dir.rglob("*")` + skip（排除 `node_modules/.venv/.git/__pycache__/.DS_Store`）。`_restore_from_minio` 只认 `ARCHIVE_NAME` 一个名字（`project.tar.gz`），**旧 `videos.zip` 存档不再被读取恢复**——这是有意的（避免 agent 存错/冗余逻辑）。

---

## 4. ③ 推送时机核实（对照代码）

| 用户描述 | 代码位置 | 核实 |
|---|---|---|
| "当前轮次对话结束后" | `supervisor.py` 收到 `line_complete` → `_finalize_turn` → `_register_artifacts` | ✅ 一致 |
| "检测 MP4 修改时间" | `core/artifacts.py::locate_output_file` 兜底 `sorted(..., key=st_mtime, reverse=True)[0]` | ✅ 一致 |
| 产物随 `turn_complete` 推送 | `yield {"type": "turn_complete", ..., "has_artifact": ...}` | ✅ 一致 |
| 崩溃轮次也要产物 | stdout EOF 分支：先 `_finalize_turn`（H6）再 `_handle_crash` | ✅ 一致 |

补充注意点：
- `artifact_exts()` 对未知 `session_type` 默认 mp4，**hyperframes 就是走默认分支**——将来若给 hyperframes 加扩展名（如 gif/webm），需要把 hyperframes 显式加进 `SESSION_ARTIFACT_EXTS`。
- `_pull_artifact_from_pod` 传的 `session_id` 必须是 derive 快照 id（`live.session_id`），与容器内 `_pod_state` 一致，否则 `/artifacts/upload` 返回 400，产物恒失败（H4）。

---

## 5. ④ hyperframes 与其它 skill 的共用 / 独有设计

### 5.1 共用的后端（三 skill 完全相同）

| 层 | 文件 | 说明 |
|---|---|---|
| 会话生命周期 | `app/session/supervisor.py` | 创建/spawn/ready/轮次执行/产物注册(`_register_artifacts`)/保留策略(`_prune_artifact_turns`)/驱逐/关闭 |
| WS 协议桥 | `app/routers/ws.py`、`app/core/adapter.py`、`app/core/protocol.py` | oh 事件 → WS 帧（delta/tool/turn_complete/approval 等） |
| REST API | `app/routers/sessions.py` | 会话 CRUD、轮次历史、**产物下载（Range/stream/source）**、workspace 文件 |
| 个人空间 | `app/routers/saved_artifacts.py` | 收藏（引用+转存）、用户/站点统计（聚合 `TurnArtifact` 行） |
| 预暖池基础设施 | `app/pool/manager.py`、`app/pool/agent.py`、`app/pool/bridge.py` | 容器生命周期、WS 桥接、`/activate` `/deactivate` `/reset` `/artifacts/upload`、`_sync_skills` 按需分发 |
| 产物定位/探测 | `app/core/artifacts.py` | `locate_output_file`（正则+rglob+mtime）、`probe_output`（ffprobe） |
| 插件框架 | `app/plugins/base.py`、`app/plugins/registry.py`、`app/plugins/identity.py` | `SkillConfig`/`ArchiverProtocol`/`SkillInfo`、注册表、身份护栏模板 |
| 运行时选择 | `app/runtime/factory.py` | `SESSION_RUNTIME` → process / container / warm_pool |
| 存储抽象 | `app/storage/s3.py` | `storage_for_kind`（local / minio） |

### 5.2 frontend vs hyperframes：后端差异对照（frontend 为参照系）

| 维度 | frontend（design-taste-frontend） | hyperframes | 影响 |
|---|---|---|---|
| `workspace_base_name` | `design-workspace` | `video-workspace` | 工作目录 `WORKSPACE_ROOT/{module}/{sid}` 与 MinIO key 均按此分层隔离 |
| `retain_artifact_turns` | 10（页面产物小） | **1**（MP4 大，仅保留当前轮） | `_prune_artifact_turns` 裁剪力度 |
| `depends_on` | 无 | 无（已移除 `pptx-to-html`） | `_sync_skills` 只分发技能自身 |
| 归档器 | `FrontendArchiver` | `HyperframesArchiver` | **两者均全工作目录打包**（tar.gz，排除 node_modules/.git 等）；hyperframes 另加 `is_file()` 过滤 |
| 归档扩展名/格式 | `project.tar.gz`（tar+gz） | `project.tar.gz`（tar+gz） | 恢复用同一 `ARCHIVE_NAME`；旧 `videos.zip` 不再读取 |
| 产物扩展名 | `html`（**显式注册**在 `SESSION_ARTIFACT_EXTS`） | `mp4`（**走默认分支**） | 改扩展名必须显式注册，否则定位不到 |
| 系统提示词 | UI 原型设计专家（含"新任务清空产物、修改任务在现有基础上改"等准则） | 宣传视频专家 | 影响 agent 行为 |
| 模块路由 | `plugins/frontend/router.py` `prefix=/ui`（`POST /ui/create` 占位） | `plugins/hyperframes/router.py` `prefix=/video`（`POST /video/create` 占位） | **两者都是占位**，真实创建均走通用 `POST /v1/sessions` |
| schema | `FrontendCreateRequest`（prompt/framework/style） | `VideoCreateRequest`（prompt/aspect_ratio/duration_hint） | 仅占位路由用到 |
| 容器 env 透传 | 无 | `QWENTTS_*`/`QWENASR_*`（Qwen 语音） | `manager._create_container` |
| 前端渲染 | HTML 内嵌预览（HtmlPreview） | `<video>` MediaPlayer | `frontend/src/platform/registry.tsx` 能力声明 |
| 图标/展示 | 🎨 "页面设计" | 🎬 "宣传视频设计" | `SkillInfo` |

**共性（不要被差异迷惑）**：两个 skill 的会话引擎、WS/REST 协议、产物注册、预暖池、`/artifacts/upload`、MinIO 三件套（产物+metadata+快照）完全同一套代码，`router.py` 均为占位 stub——新增真实端点时应走 `sessions.py` 通用能力。

### 5.3 hyperframes 独有设计

| 差异点 | 位置 | 内容 |
|---|---|---|
| 系统提示词 | `plugins/hyperframes/prompts.py` | 宣传视频专家角色（基于 `identity.py` 身份护栏模板） |
| 归档策略 | `plugins/hyperframes/archiver.py` | `HyperframesArchiver`：`ARCHIVE_NAME="project.tar.gz"`，**全工作目录打包**（对齐 frontend），`is_file()` 过滤 |
| 视频模块 REST 路由 | `plugins/hyperframes/router.py` + `schemas.py` | `POST /video/create`、`GET /video/templates` —— **目前是占位实现**（`session_id="placeholder-video"`，未对接真实会话），真实创建走通用 `POST /v1/sessions`（body 带 `session_type=hyperframes`） |
| SkillConfig 差异 | `plugins/registry.py` | `workspace_base_name="video-workspace"`、`retain_artifact_turns=1`、`depends_on` 为空 |
| 产物扩展名 | `core/artifacts.py` | hyperframes 走默认 `("mp4",)`（`SESSION_ARTIFACT_EXTS` 未显式注册） |
| Qwen 语音透传 | `pool/manager.py::_create_container` | `QWENTTS_*` / `QWENASR_*` 环境变量原样透传（hyperframes 技能内 QwenTTS/QwenASR 依赖） |
| 前端能力声明 | `frontend/src/platform/registry.tsx` | `artifactMediaTypes: ['video/mp4']`、MediaPlayer 渲染 |

### 5.4 给"增加/修改功能"的开发指引

1. **加一个 MP4 以外的视频产物类型**（如 gif/webm）：改 `core/artifacts.py::SESSION_ARTIFACT_EXTS` 显式注册 hyperframes 的扩展名；前端 `registry.tsx` 相应更新 `artifactMediaTypes`。
2. **改打包范围/格式**：改 `HyperframesArchiver.collect_files` / `create_archive` / `extract_archive`（当前已全工作目录 tar.gz）。
3. **加新会话级 REST 端点**：建议在 `plugins/hyperframes/router.py` 挂 `APIRouter(prefix="/video")`，通过 `sessions.py` 的通用能力（`create_session` / `get_supervisor`）对接，而非占位返回。
4. **加 skill**：仿照 `plugins/hyperframes/` 四件套（`__init__.py` 导出 archiver + `register()`、`prompts.py`、`archiver.py`、`router.py`、`schemas.py`），再在 `registry._register_builtins()` 注册 `SkillConfig`/`SkillInfo`/archiver/router；前端在 `registry.tsx` 增加 `AgentDescriptor`。

---

## 6. 附：与产物相关的主要调用链文件清单

| 文件 | 角色 |
|---|---|
| `app/session/supervisor.py` | `_register_artifacts` / `_pull_artifact_from_pod` / `_prune_artifact_turns` / `_finalize_turn` |
| `app/core/artifacts.py` | `locate_output_file`（mtime 兜底）/ `probe_output` / `artifact_exts` |
| `app/pool/agent.py` | `upload_artifact`（容器内定位）/ `_save_to_minio` / `_restore_from_minio` / `_sync_skills` |
| `app/pool/manager.py` | 池容器创建（env 透传、binds）、`acquire`/`release` |
| `app/plugins/hyperframes/archiver.py` | `project.tar.gz` 全工作目录归档/恢复（对齐 frontend） |
| `app/plugins/frontend/archiver.py` | `project.tar.gz` 全工作目录归档/恢复（参照系，见 §5.2） |
| `app/plugins/drawio/archiver.py` | `diagrams.tar.gz` 仅图表文件归档/恢复（对照） |
| `app/plugins/registry.py` | `SkillConfig`（video-workspace / retain=1 / depends_on 空） |
| `app/routers/sessions.py` | `GET /{sid}/turns/{idx}/artifact`（Range/stream/inline） |
| `app/storage/s3.py` | `storage_for_kind` 对象存储抽象 |
| `frontend/src/modules/workspace/MediaPlayer.tsx` | HTML5 `<video>` 播放器（Range 流式） |
| `frontend/src/platform/registry.tsx` | `artifactMediaTypes: ['video/mp4']` |
