# minimax-h3-prompt-writing（MiniMax H3 提示词改写）后端接入指南

> 本文档针对 `backend/app/plugins/minimax_h3_prompt_writing` 及其依赖的会话 / 产物 /
> 归档链路做代码级核实，供**其他前端 / 后端接入该能力域**时参考。
> 核实基线：当前 `wmd` 分支源码；通用的会话协议细节见 [API_DOCUMENTATION.md](API_DOCUMENTATION.md)，
> 产物 / 归档通用机制见 [HYPERFRAMES_ARTIFACT_PIPELINE.md](HYPERFRAMES_ARTIFACT_PIPELINE.md)（两者不再重复）。

---

## 0. 结论速览

| 问题 | 核实结论 |
|---|---|
| 这个模块做什么？ | 把用户的多模态请求（文本 / 首尾帧图片 / 参考图片、视频、音频）改写为符合 **MiniMax H3 视频生成模型**规范的提示词，支持 T2VA / I2VA / FL2VA / L2VA / Ref2VA 五种输入模式。agent 纯文本改写，不渲染视频。 |
| 如何调用？ | 与三大既有能力域**完全同一套会话链路**：`POST /v1/sessions`（`session_type="minimax-h3-prompt-writing"`）→ WS `/v1/sessions/{sid}/ws` 流式（或 REST `/turns` 兜底）。 |
| 最终提示词从哪拿？ | **推荐：助手回复文本**（REST `GET /turns` 的 `assistant_text` / WS `delta` + `final` 覆写）。agent 同时会把提示词写入工作区 `h3-prompt.txt`（随会话归档持久化）。 |
| 产物（TurnArtifact）链路可用吗？ | **当前不可用**：`SESSION_ARTIFACT_EXTS` 未注册该类型 → 走默认 `("mp4",)` → 工作区里没有 MP4，`has_artifact` 恒为 `false`。消费 `assistant_text` 即可；如需 `.txt` 产物下载/收藏，见 §4.3 的一行改造。 |
| 会话归档如何隔离？ | `workspace_base_name="h3-prompt-workspace"`，MinIO key `{login_name}/h3-prompt-workspace/{sid}/`，全工作目录 `project.tar.gz`（继承 `HyperframesArchiver`）。 |
| 插件路由能用吗？ | `POST /h3-prompt/create` 是**占位骨架**（同 `/ui`、`/drawio`、`/video`），真实创建请走 `POST /v1/sessions`。 |

---

## 1. 模块定位：技能内容与改写规范

技能源码在 `skills/h3-prompt-writing/`（随 compose 挂载 `/skills`，会话激活时由
`app/pool/skills.py` 按需注入容器 `/root/.openharness/skills/h3-prompt-writing/`）：

| 文件 | 作用 |
|---|---|
| `SKILL.md` | 技能入口：工作流（判定输入模式 → 读对应指南 → 按规范输出）与输出规则 |
| `references/base-en.txt` | 基础模式（T2VA / I2VA / FL2VA / L2VA）指南：Final Prompt Structure，三字段 `integrated_multimodal_description` / `overall_soundscape` / `non_diegetic_music` |
| `references/ref-en.txt` | 全参考模式（Ref2VA）指南：六段式 `subject_definitions` / `summary` / `retention_analysis` / `detailed_description` / `overall_soundscape` / `non_diegetic_music` |

**输入模式判定**（用户未明确时 agent 按素材自动判定并在回复开头说明）：

| 模式 | 输入素材 | 关键差异 |
|---|---|---|
| T2VA | 仅文本 | 无对齐指令，直接输出三字段 |
| I2VA | 首帧图 | 首行固定首帧对齐指令（0.00s），从首帧向前发展 |
| FL2VA | 首帧 + 尾帧图 | 描述两帧间连续路径，一般单镜头 |
| L2VA | 仅尾帧图 | 推断合理开头，收敛落到尾帧 |
| Ref2VA | 多图 / 多视频 / 多音频参考 | 六段式改写，参考标签（`<Picture 1>` 等）全段一致 |

硬性输出约束（已写入插件系统提示词）：改写正文用英文（对话 / 歌词 / 画面文字保留原语言）、
描述总时长与目标视频长度一致（4~15 秒）、禁抽象词、提示词同时落盘工作区 `h3-prompt.txt`。

---

## 2. 后端插件结构（代码级）

插件包 `backend/app/plugins/minimax_h3_prompt_writing/`（五件套，仿 `hyperframes`）：

| 文件 | 内容 |
|---|---|
| `__init__.py` | 导出 `H3PromptWritingArchiver` + `register()`（自动发现入口；实际由 `registry._register_builtins()` 注册） |
| `prompts.py` | 系统提示词：角色护栏（`IDENTITY_GUARD_TEMPLATE`）+ 工作区护栏（`WORKSPACE_GUARD`）+ 技能工作流 + 输出规范 + 离线容器声明 |
| `archiver.py` | `H3PromptWritingArchiver(HyperframesArchiver)`：全工作目录 tar.gz，零自有逻辑（继承） |
| `schemas.py` | `H3PromptCreateRequest`（`prompt` / `input_mode` / `duration_hint`）· `H3PromptSessionResponse`（仅占位路由使用） |
| `router.py` | `APIRouter(prefix="/h3-prompt")`：`POST /create`（占位）、`GET /modes`（返回五种输入模式） |

注册位置 `app/plugins/registry.py::_register_builtins()`，关键 `SkillConfig` 取值：

| 字段 | 值 | 说明 |
|---|---|---|
| `skill_dir` | `h3-prompt-writing` | 指向 `/skills` 下的技能目录（注入容器的目录名） |
| `skill_name` | `minimax-h3-prompt-writing` | **注册表键 = session_type**（`SKILL_REGISTRY[skill_name]`，必须与调用方传的 `session_type` 一致；`skill_dir` 才是磁盘目录名，两者可不同） |
| `display_name` / description | 「MiniMax H3 提示词改写」 | `GET /v1/sessions/skill-types` 与 `SkillInfo`（图标 📝，display_name「H3 提示词改写」）已同步出现 |
| `workspace_base_name` | `h3-prompt-workspace` | 工作区 `{WORKSPACE_ROOT}/h3-prompt-workspace/{sid}`，MinIO 模块隔离 |
| `retain_artifact_turns` | `10` | 提示词为纯文本，保留最近 10 轮 |
| `depends_on` | 空 | 仅注入 `read-document`、`icons`、`h3-prompt-writing` 三个技能目录 |
| `extra_args` | `["--append-system-prompt", SYSTEM_PROMPT]` | 经池容器启动参数注入 agent |

> ⚠️ **新增 session_type 的 DB 迁移**：`session_type` 列是 PostgreSQL **原生枚举类型**
> `sessiontype`（`app/db/models.py::SessionType`），不是普通字符串列 —— 新增技能时除
> 枚举成员外，还依赖 `app/db/init.py::init_db()` 的 `ALTER TYPE ... ADD VALUE IF NOT
> EXISTS` 幂等补齐存量库（PG 原生枚举不随 `create_all` 更新）。本模块上线时已走该
> 路径；后续新增技能沿用同一机制即可。

---

## 3. 接入方式（其他前端 / 后端）

### 3.1 创建会话（REST，与既有能力域完全一致）

```bash
curl -s -X POST -H "X-User-Login-Name: <login>" -H "Content-Type: application/json" \
  -d '{"session_type": "minimax-h3-prompt-writing"}' \
  http://<host>/design_agent/v1/sessions
```

- 返回 `201` + `SessionResponse`（`status=live`，含 `ws_url`）。配额 / 准入 / 401 语义见 API 文档 §2.2。
- 会话创建时 `input_mode` / `duration_hint` 无需传参：模式由 agent 按首轮消息内容判定，
  目标时长写进首轮 `text`（如「改写为 8 秒的 T2VA 提示词：……」）。`plugins/.../schemas.py`
  里的字段仅服务占位路由，通用链路不读取。

### 3.2 提交改写请求并取回提示词

**流式（推荐）**：连 `WS /v1/sessions/{sid}/ws?user_login=<login>`，`submit` 提交请求，
`delta` 流式收改写过程，`turn_complete` 表示该轮结束。`final: true` 的 `delta` 是权威全文。

**REST 兜底（程序化接入最简路径）**：

```bash
# 同步阻塞至该轮完成（会话须在本节点 live；COLD 先 POST /activate 或 WS resume）
curl -s -X POST -H "X-User-Login-Name: <login>" -H "Content-Type: application/json" \
  -d '{"text": "把以下需求改写为 8 秒 T2VA 提示词：……"}' \
  http://<host>/design_agent/v1/sessions/{sid}/turns
# 响应体 assistant_text 即改写后的完整 H3 提示词（纯文本）
```

多轮迭代：同一会话继续 `submit` / `POST /turns`（如「把第 3 个镜头改成雨天」），
agent 按 `SKILL.md` 工作流在原上下文上修订，并将新版本写入 `h3-prompt-v2.txt` 递增命名。

### 3.3 多模态参考素材（Keyframe / Ref2VA 模式）

- 输入侧文件上传走 `POST /v1/sessions/{sid}/files`（multipart，字段 `file`），
  agent 经 `read-document` 技能解析。前端上传按钮的 accept 为 pdf / docx / pptx / html。
- **注意**：参考**图片 / 视频 / 音频**素材的上传 → 容器内可见 → 提示词引用标签的完整链路
  当前未打通（前端 accept 未含图片，上传文档经 `read-document` 转文本后图像信息丢失）。
  接入 Keyframe / Ref2VA 模式前，请先确认素材通道已按需扩展，否则仅 T2VA 可用。

### 3.4 统计埋点口径

`POST /v1/stats/module-access` 与 `/v1/stats/*` 聚合当前**只接受三个 session_type**
（`design-taste-frontend` / `drawio-skill` / `hyperframes`，见根 README「分模块使用统计」）。
本模块的访问/会话数据会进入 `conversations`（会话数 / 轮数可查），但**不参与模块访问埋点**；
需要纳入统计时须扩展 `app/stats` 的模块白名单。

---

## 4. 产物与归档链路（与通用机制的差异点）

### 4.1 产物注册：当前 `.txt` 不会被注册为 TurnArtifact

通用产物链路（`supervisor._register_artifacts` → `locate_output_file` → storage → `TurnArtifact`）
对全部技能一致，但产物扩展名按 `app/core/artifacts.py::SESSION_ARTIFACT_EXTS` 路由：

```python
SESSION_ARTIFACT_EXTS = {
    "design-taste-frontend": ("html",),
    "drawio-skill": ("svg", "png"),
}   # 未注册类型回退 ("mp4",)
```

`minimax-h3-prompt-writing` 未注册 → 回退 `("mp4",)` → 工作区内无 MP4 →
`has_artifact` 恒 `false` → 产物下载 / 前端预览 / 收藏 / 完成数统计对该模块**均不生效**。

### 4.2 推荐消费方式

- **助手文本**：`GET /v1/sessions/{sid}/turns` 的 `assistant_text`（或 WS `delta final`）——
  系统提示词已强制 agent 在回复中以纯文本代码块完整输出最终提示词，这是当前唯一可靠的取数路径。
- **工作区文件**：`h3-prompt.txt` 随全工作目录归档到
  `{MINIO_BUCKET}/{login_name}/h3-prompt-workspace/{sid}/project.tar.gz`，可用于事后审计 /
  离线解析（解包 tar.gz 取文件），不作为在线取数路径。

### 4.3 可选改造：启用 `.txt` 产物链路（一行 + 注意点）

在 `SESSION_ARTIFACT_EXTS` 增加 `"minimax-h3-prompt-writing": ("txt",)` 即可让 `h3-prompt*.txt`
按 mtime 最新注册为 TurnArtifact（下载 / 收藏 / `artifact-counts` 随即生效）。注意：

- `locate_output_file` 是全目录 `rglob("*.txt")` + mtime 兜底，工作区内其它 `.txt`
  （如用户上传的说明文本）可能被误定位 —— 注册前评估命名隔离（或改为让 agent 写入
  `output/h3-prompt.txt` 子目录并保持递归扫描取最新的现状）。
- 前端如需内嵌预览，在 `frontend/src/platform/registry.tsx` 为该能力域声明
  `artifactMediaTypes: ['text/plain']`。

### 4.4 归档 / 恢复（无差异，三件套完整可用）

停用（`/deactivate`，由前端导航离开触发）时上传：`project.tar.gz`（全工作目录）+
`metadata.json` + `session-state.tar.gz`（oh 快照），恢复对称。机制细节直接复用
[HYPERFRAMES_ARTIFACT_PIPELINE.md](HYPERFRAMES_ARTIFACT_PIPELINE.md) §3，模块名替换为
`h3-prompt-workspace` 即可，不再重复。

---

## 5. 附：主要文件清单

| 文件 | 角色 |
|---|---|
| `skills/h3-prompt-writing/SKILL.md` | 技能入口（工作流 / 输出规则） |
| `skills/h3-prompt-writing/references/base-en.txt` | T2VA / I2VA / FL2VA / L2VA 改写指南 |
| `skills/h3-prompt-writing/references/ref-en.txt` | Ref2VA 六段式改写指南 |
| `backend/app/plugins/minimax_h3_prompt_writing/__init__.py` | 插件入口 + `register()` |
| `backend/app/plugins/minimax_h3_prompt_writing/prompts.py` | 系统提示词（护栏 + 工作流 + 输出规范） |
| `backend/app/plugins/minimax_h3_prompt_writing/archiver.py` | `H3PromptWritingArchiver`（继承全目录 tar.gz） |
| `backend/app/plugins/minimax_h3_prompt_writing/router.py` / `schemas.py` | `/h3-prompt` 占位路由 + 请求模型 |
| `backend/app/plugins/registry.py` | `SkillConfig` / `SkillInfo` / archiver / router 注册（`_register_builtins()`） |
| `backend/app/core/artifacts.py` | `SESSION_ARTIFACT_EXTS`（该模块未注册 → §4.1 差异） |
| `backend/app/pool/skills.py` | 技能目录按需打包注入容器（`skill_dir` 消费点） |
| `backend/docs/API_DOCUMENTATION.md` | 会话 / WS / REST 通用协议 |
| `backend/docs/HYPERFRAMES_ARTIFACT_PIPELINE.md` | 产物推送与 MinIO 归档通用机制 |
