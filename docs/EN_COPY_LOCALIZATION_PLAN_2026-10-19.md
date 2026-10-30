# 用户可见英文文案中文化方案（2026-10-19）

> 范围决策（你已确认）：**A（兜底改写）+ B（补高价值映射）一起做**；
> **通道 3（中文句 + `{exc}` 英文尾巴）、通道 4（工具 `output`）不改**；
> 沿用「不改 `OpenHarness/` 源码、不重建镜像」的既有约束。

## 一、英文进入用户视野只有两条路（已逐条核实）

| 通道 | 唯一出口 | 为什么会漏 |
|---|---|---|
| 1. 轮次错误（含历史页 `error_message` 回显） | [`_oh_error_zh`](../backend/app/session/turn.py) L107-121，被 L229（就绪泵）、L1052（事件泵）、L1209（`_map_event`）**三处共用** | 函数末尾 `return message` —— 未命中特征表就**原样透传英文** |
| 2. 审批卡片的说明文字 | [`_map_event`](../backend/app/session/turn.py) L1200-1207 把 oh 的 `modal` 整包透传；前端 [ApprovalCard.tsx L171-174](../frontend/src/components/Chat/ApprovalCard.tsx) 原样渲染 `modal.reason` | reason 来自 oh [`permissions/checker.py`](../OpenHarness/src/openharness/permissions/checker.py) L92-156，**全部是英文** |

补充事实（决定设计细节）：

- `_OH_ERROR_ZH = {"API error": "模型接口调用失败，请稍后重试"}` 走 `dict.get(整条消息)` 的**精确匹配**，而 oh 发的是 `API error: Error code: 429 - {…}` → **这条映射永远命不中，是死代码**。
- `modal_request` 的 `[oh-event] modal_request kind=… rid=…` 日志行（[recovery_context.py L260-264](../backend/app/session/recovery_context.py)）**不含 reason**。若只翻译不落原文，说明信息会永久丢失 → 本方案要求同时补日志。
- error 事件在到达 L1051 分支之前，已由 L931-943 的 `_event_log_line` 以 `[oh-error] {英文原文}` 落会话日志。**【审核修正】截断上限是 `_EVENT_LOG_CHARS = 600`**（`recovery_context.py:101`，`_clip_text` 默认参数 L142），**不是** `_DELTA_LOG_CHARS = 4000`（后者只用于 assistant delta 累积）。
- `_await_approval` 只登记 future + 超时任务（L1262-1337 结尾 `create_task` 后即返回），审批帧**唯一**由 `_map_event` 发出 → 改写 reason 只需一处挂钩。

**已确认不可见、无需处理**：`transcript_item`（含 `Interrupted by user.`、斜杠命令 `Memory extraction skipped:` / `Voice mode enabled.` 等 CommandResult）、`state_snapshot`、`tasks_snapshot`、`compact_progress`、未知 `event` 透传帧。依据：前端 `READY_SIGNAL_FRAMES` 白名单（useWebSocket.ts L37-49）不含这些类型，且 `switch` 无 `default` 分支 → 静默忽略；`sessionServiceAdapter.ts` 对 `event/system/turn_retrying` 等显式 `return null`。

## 二、A：兜底改写（一处治全类）

### A1 顺序铁律：先分类，后翻译
`_retriable_model_error_kind`（空回复催答方案新增）与 `EMPTY_REPLY_LABEL` 的匹配依赖**原始英文**。兜底一旦改写原文，「已翻译文本二次判定」就会失效。因此事件泵的顺序必须是：

```
raw = event.message
kind = 分类(raw)            # 用原文分类
zh   = 中文化(raw)          # 分类之后才翻译
```
现 L1052-1053 实际是 `_is_empty_reply(raw) or _is_empty_reply(zh)` 的**双输入**（不是纯「先翻译后分类」），因此本项从「必须调整」降为**可选改造**：
- 保留双输入（推荐，改动最小）：`kind` 判定先跑，已经等价于「先分类后翻译」的效果；
- 若改为「先分类（只看 raw）后翻译」，需同时说明：空回复方案表里的中文标签兜底（`EMPTY_REPLY_LABEL` / `MODEL_ERROR_LABEL`）意义会弱化 —— 真实路径里 raw 总是先到（oh 每轮都发英文原文），中文入表只是防御性保险；
- 另注（已核实）：`_map_event` 的 error 分支（L1208-1209）在生产路径**不可达** —— `_map_event` 全仓唯一调用点是 L1092（已 grep 确认），而 error 事件在 L1047-1091 全部 `continue` 掉了。它属防御性分支，但同样调 `_oh_error_zh`，所以 A2 的改动对它自动生效。

### A2 `_oh_error_zh` 新行为
```python
def _oh_error_zh(message: str | None) -> str | None:
    """把 oh error 事件的英文原文映射为中文一句话；未命中给中文兜底，绝不透传英文。"""
    if not message:
        return message
    text = message.strip()
    for marker, zh in _OH_ERROR_PATTERNS:      # 顺序敏感，见 B1
        if marker.lower() in text.lower():
            return zh
    code = _extract_status_code(text)          # 见 A3，取不到则 None
    if code:
        return f"模型接口调用失败（HTTP {code}），请稍后重试或切换其它模型"
    return "模型响应异常，请稍后重试或切换其它模型"
```
- **删除** `_OH_ERROR_ZH` 精确匹配字典（死代码）。【实施修正】其「API error」语义**不**降级为 B1 特征串：它是所有上游错误的统一前缀，入表会抢在 HTTP 码兜底之前命中、使 `Error code: 502` 这类丢掉码号；未登记的 `API error: …` 自然落到下面的带码/无码兜底。
- 未知错误不再原样返回 —— 这是本方案的核心收益：新出现的英文形态**默认就是中文**，不需要每出现一次就补一次表。

### A3 状态码提取
`_extract_status_code(text) -> int | None`：正则取 `Error code:\s*(\d{3})` 或 `status[_ ]code[=: ](\d{3})`；**只对 4xx/5xx 生效**；2xx/3xx 视为 None（不应把 200 当错误码展示）。

### A4 兜底句里要不要拼英文原文 —— 已定稿：**不拼**
理由：把 `(原始: API error: Err…)` 塞进中文句子，正是你在通道 3 里排除掉的中英混排形态；且 `[oh-error]` 会话日志保留了原文。

**【审核修正】原文的唯一留存处就是 `[oh-error]` 日志，不能指望 `turn.tool_events`**：`_note_model_error_event`（`turn.py:1551-1560`）写入的是**已翻译的中文** `message`（`_clip_text(…, 300)`），不是英文原文。两个直接推论：
1. 原文超过 `_EVENT_LOG_CHARS`（600 字）时，`[oh-error]` 行尾部也会被截掉 —— 兜底不留原文的代价比原描述略高，已记入第九节风险；
2. 历史页/恢复叙述里看到的始终是中文，不存在「库内还有英文原文可查」的退路。
> ✅ 2026-10-19 已确认：未命中就只给中文，不拼英文原文（原待确认项已关闭）。

### A5 连带影响
三个调用点（L229 / L1052 / L1209）共用同一函数，改一处即全盖；`turn_error` 落库的 `error_message` 从此为中文（历史记录不回改）。

## 三、B：补映射（定稿文案，请逐条审）

### B1 模型/网关侧：`_OH_ERROR_PATTERNS` 新增与排序

**排序原则（唯一口径）**：**具体语义串 > 显式状态码串 > 无码通用串 > HTTP 码兜底**。例：`API error: Error code: 400 - {…maximum context length…}` 必须落「上下文超长」而不是通用 400；`Error code: 403 - AccessDenied.Unpurchased` 必须落「模型未开通」。

| 顺序 | 特征串（英文，小写匹配） | 定稿中文 |
|---|---|---|
| 1 | `empty assistant message` | `模型未返回内容（空回复）`（现有，不变） |
| 2 | `unexpected backend error` | `模型异常，请重新发送或尝试切换其它可用模型`（现有，随空回复方案统一词表） |
| 3 | `accessdenied.unpurchased` | 现有不变（模型未开通） |
| 4 | `access to model denied` | 现有不变（**实施修正**：原表把它排到 11，会退到通用 403 之后 —— 403 响应体常带这句，按「具体 > 通用」原则必须留在状态码之前） |
| 5 | `model_not_found` | 现有不变 |
| 6 | `maximum context length` / `context_length_exceeded` | **新增**：`对话内容已超出模型上下文上限，请开启新会话继续` |
| 7 | `rate limit` / `too many requests` | **新增**：`模型调用过于频繁（429），请稍后重试或切换其它模型` |
| 8 | `overloaded` | **新增**：`模型服务当前过载，请稍后重试或切换其它模型` |
| 9 | `invalid api key` / `incorrect api key` | **新增**：`模型鉴权失败，请尝试切换其它可用模型`（实施时按 B-3 定调统一，原拟「联系管理员」已废弃） |
| 10 | `error code: 401` | 现有不变（`模型鉴权失败（401），请尝试切换其它可用模型`） |
| 11 | `error code: 403` | 现有不变（`模型访问被拒绝（403），请尝试切换其它可用模型`） |
| 12 | `network error:` | 现有不变 |
| 13 | `unauthorized` | **新增**：`模型鉴权失败，请尝试切换其它可用模型` |
| — | ~~`api error`~~ | **实施修正：不登记**（理由见 A2）——入表会遮蔽 HTTP 码兜底，未命中的 `API error: …` 由下一行接管 |
| — | 未命中 | 带 4xx/5xx → `模型接口调用失败（HTTP {code}），请稍后重试或切换其它模型`；无码 → `模型响应异常，请稍后重试或切换其它模型` |

**【审核修正】原表把 `unauthorized` 排在显式状态码之前会遮蔽 401/403**（网关 401/403 响应体常含 `Unauthorized`/`Forbidden` 字样，导致带码错误一律落同一句无码文案，丢掉状态码线索）。本方案取舍：**带码串优先（更可排查）**，`unauthorized` 下移到 13，只兜「没带码的鉴权失败」。

**【实施定调 B-3】所有鉴权类文案的行动建议统一为「尝试切换其它可用模型」**（你已定）。因此三条鉴权条目（9/10/13）之间的区分点不再是「找谁」，而是**带不带码号**：`（401）` 仅出现在显式码条目里。

### B2 权限 reason：新增 `_OH_PERMISSION_REASON_ZH` + 兜底
挂钩点：`_map_event` 的 `modal_request` 分支 —— 只对 `kind == "permission"` 改写 `modal["reason"]`；
`kind == "edit_diff"` 无 reason 字段；**`kind == "question"` 一律不改**（问题文本由模型自产，属通道 5）。

| 特征串（oh 原文） | 定稿中文 |
|---|---|
| `sensitive credential path` | `该路径属于敏感凭据文件，平台已拒绝访问` |
| `is explicitly denied` | `该工具已被禁用，需要管理员放开配置` |
| `matches deny rule` / `matches deny pattern` | `该操作命中了禁止规则，已拒绝` |
| `plan mode blocks mutating tools` | `规划模式下不允许修改文件，退出规划模式后可继续` |
| `mutating tools require user confirmation` | `交互审批模式下修改类操作需要你确认；点「允许一次」继续，或切到「全自动」免确认`（文案按【审核修正】与 UI 标签对齐：`PolicySelector.tsx:16` 的 label 是「交互审批」而非「默认模式」） |
| `read-only tools are allowed` / `auto mode allows all tools` | 不改（`allowed=True` 不进审批卡片） |
| 未命中 | 兜底：`该操作需要你确认后才会执行` |

实现细节（三条均由【审核修正】得来）：
- **大小写不敏感必须写**：本表特征串全小写，而 oh 原文首字母大写（`Plan mode blocks…` / `Mutating tools require…`，`checker.py:138-151`），不降级大小写则 6 条映射大半命不中。做法：**与 B1 共用同一个匹配函数**（`_match_marker_zh(text, table)` 内部统一 `text.lower()`），避免两张表各写一份口径。
- **改写用拷贝，不原地改**：`_map_event` 里现 `modal = event.modal or {}` 是 `BackendEvent` 的**引用**，原地 `modal["reason"] = …` 会污染事件对象（当前时序不出事，属 aliasing 隐患）。改为 `modal = {**(event.modal or {}), "reason": _oh_permission_reason_zh(…)}`，把改写后的新字典放进帧里。
- **未识别日志挂 `_map_event` 的 permission 分支，不挂 `_await_approval`**（【审核修正】）：full_auto 下 permission modal 走 `_auto_approve_modal`（`turn.py:985-992`），**不进 `_await_approval`**，挂那里会漏掉整条 full_auto 路径。而 `_map_event`（L1092）是两条路径共同的发帧点（已核实），日志与改写同处一行代码，既不漏也不重复。

配套要求（否则丢信息）：
- 兜底命中时补一条会话日志 `[approval] 未识别权限说明 请求={rid} 原文={reason}`（位置见上）；
- 无论是否命中，把**原始 reason** 并入现有 `_event_log_line` 的 `modal_request` 分支输出（现仅记 kind 与 rid），保证翻译后仍可回溯。
- `bash_hint`（oh 追加在 reason 尾部）不单独翻译：`Mutating tools require…` 命中后返回固定中文，尾部命令提示随原文进日志。

## 四、实现清单（文件 → 改动）

| 文件 | 改动 |
|---|---|
| `backend/app/session/turn.py` | 删 `_OH_ERROR_ZH`；重写 `_oh_error_zh`（A2）；新增 `_extract_status_code`、`_match_marker_zh`（B1/B2 共用）、`_OH_PERMISSION_REASON_ZH`、`_oh_permission_reason_zh`；`_map_event` 的 `modal_request` 分支：拷贝式改写 permission reason + 未识别日志。事件泵 error 分支的 A1 属**可选**（保留双输入即可） |
| `backend/app/session/recovery_context.py` | `modal_request` 日志行追加 `reason=` 原文（`_clip_text`，上限 `_EVENT_LOG_CHARS`=600） |
| `backend/tests/test_user_facing_copy_zh.py`（新建） | 见第五节 |
| `frontend` / `design-ui-frontend` | **零改动**（审批卡片只渲染后端给的 reason；`TOOL_LABELS`/`CATEGORIES` 已是中文） |

`_OH_ERROR_PATTERNS` 本身已是有序 tuple（顺序即优先级，不需换类型），但现实现用 `marker in text` 做**大小写敏感**匹配 —— 需统一改为 `marker.lower() in text.lower()`，与 `_retriable_model_error_kind` 口径一致（新增的 `rate limit` 等小写串才能命中 oh 首字母大写的原文）。

## 五、测试计划（遵守「后端测试只在既有 Docker 环境内跑」）

新增 `backend/tests/test_user_facing_copy_zh.py`：
- `_oh_error_zh` 对 **6 条**新增特征串各一例（上下文超长 / rate limit / overloaded / api key / unauthorized / api error，含 `API error: Error code: 429 - {…rate limit…}` 这类复合原文）；
- 断言「任意未识别 error 也必须返回中文」（【审核修正】断言方式）：**按词表剔除后再查英文**，不能笼统写成「不含任何 ASCII 字母」—— 带码兜底句里含 `HTTP`、文案里含 `429`/`401` 等数字。做法：`assert not re.search(r"(error|denied|request|permission|assistant|unauthorized|invalid|timed out|failed)", result, re.I)`；
- **遮蔽回归（对应 B1 排序修正）**：`API error: Error code: 401 - {'message': 'Unauthorized'}` 必须落「模型鉴权失败（401）…」**而不是** unauthorized 的「找管理员」文案；反之 `API error: Unauthorized`（无码）必须落「找管理员」；`Error code: 403 - Incorrect API key` 类复合体按表内顺序逐条定期；
- `_extract_status_code`：`Error code: 429` / `status code=503` / 无码 / `200` 不提取；
- 顺序敏感回归：`API error: Error code: 400 - {…maximum context length…}` 必须落「上下文超长」而非通用兜底；`API error: Error code: 403 - AccessDenied.Unpurchased` 必须落「模型未开通」；
- `_oh_permission_reason_zh`：6 条命中 + 未命中兜底；`kind == "question"` 的 modal 不被改写（断言 reason/question 原样）；
- 与空回复方案的接口回归：`_retriable_model_error_kind(EMPTY_REPLY_RAW) == "empty_reply"` 在「先分类后翻译」改造后仍成立（防止兜底改写打断催答链路）。

执行：`docker start openharness-postgres design-agent-backend` → `docker exec -w /opt/design-agent-backend design-agent-backend /opt/venv/bin/python -m pytest tests -q -p no:cacheprovider`（`conftest._ensure_test_db` 需真实 PG）。退路顺序与空回复方案一致：**先**在容器运行期临时装依赖（`/opt/venv/bin/pip install pytest pytest-asyncio aiosqlite`，不固化进镜像、不改 Dockerfile）；**装不上（PyPI 不可达）才**把临时断言脚本 `docker cp` 进容器 `/tmp`、直接 import 这些纯函数跑校验，跑完删除（不写仓库树、不新建镜像），并如实报告 pytest 未跑通的原因。**不在宿主机跑后端测试。**

## 六、与《模型空回复催答加强》方案的实施顺序（已确认）

两者都改 `turn.py` 常量区与事件泵 error 分支，**必须串行，先空回复、后中文化**（你已认可）：

1. 先做空回复方案（额度 2 + 终态「模型异常，请稍后重试」+ 可重试分类），提交；
2. 再做本方案（此时 `_OH_ERROR_PATTERNS` 第 2 条已是统一后的「模型异常」，A1 的「先分类后翻译」改造才有针对性），提交；
3. 若合并在一次提交里做，风险是催答链路（依赖英文原文匹配）与兜底改写（吞掉英文原文）互相打断，回归面难定位。

**跨方案子串约束（已实施）**：本方案的兜底句曾因「模型异常」四个连续字与空回复方案的催答判据冲突。实施 B-4（终态加计数）时已把判据**窄化为完整句** `_OH_UNEXPECTED_BACKEND_ERROR_ZH`，因此今后无论终态/兜底句怎么写，都不会再被误扫进催答表（用例 `test_retriable_kind_uses_full_sentence_marker` 锁住）。

## 七、提交

每个方案**独立一次 commit**，遵循 `type(scope): 中文简短描述`：

```
fix(session): 用户可见英文文案统一中文化

- _oh_error_zh 未命中不再透传英文，改中文兜底并提取 HTTP 码
- 删除失效的 API error 精确匹配死代码，补 429/上下文超长/5xx/密钥类映射
- 审批卡片权限说明按特征映射为中文，原文与未识别项落会话日志
```
只 commit 不 push；`git add` 逐个指定（本方案 3 个后端文件），不用 `-A`。

**方案文档归档方式**：你 2026-10-19 要求把实施结果写进方案并提交一版 git，因此两份方案文档（本文与《模型空回复催答加强》）随一次**单独的 `docs:` commit** 入库，不混进代码 commit。

## 八、明确不做（含你已排除项）

- 通道 3：`后端桥接断开：{exc}`、`会话恢复失败: {exc}`、`服务容量已满，请稍后重试: {exc}`、`模型已保存为…（{exc}）`、`收藏转存失败: {exc}` 等中英混排尾巴 —— **保持现状**；中文/英文冒号混用亦不统一。
- 通道 4：`tool_end.output`（`File not found: …`、`Permission denied for …`、`Sandbox: …`、bash 原始输出）—— **不翻译**，也不加中文摘要行。
- 通道 5：模型自产文本（assistant 正文、`todo_markdown`、`question` 卡片）—— 不改代码。
- 不改 `OpenHarness/` 源码、不重建镜像、不改 Dockerfile。**本方案自己不新增环境变量**；仅因空回复方案的【已定 C1】会在 compose 的 backend `environment` 新增一行 `EMPTY_REPLY_RETRY_LIMIT` 透传 —— 那属那边的改动面，不往本方案里叠加。
- 不改前端（本方案后端一处搞定）。
- 历史 `conversation_turns.error_message` 里的英文不回改、不清洗。

## 九、风险

- **信息量下降（已接受，但代价比原估略高）**：兜底改写后，未知错误在 UI 上只剩一句中文，具体原因只能看 `[oh-error]` 会话日志；而该日志被 `_clip_text` 截到 **600 字**（`_EVENT_LOG_CHARS`），且 `turn.tool_events` 里落的是**已翻译中文**（见 A4 修正）—— 原文超 600 字时尾部一并丢弃。pydantic 的 `Invalid request: 1 validation error for …` 很容易超 600 字，属已知盲区；若不可接受，需调高 `_EVENT_LOG_CHARS`（本方案默认不动）。
- **误判风险**：`_extract_status_code` 可能把错误正文里的无关数字当状态码 —— 因此只认 `Error code: NNN` / `status code=NNN` 两种显式形态，且只接受 4xx/5xx。
- **链路耦合（已经审核修正为低风）**：兜底吞掉英文原文，理论上会打断空回复方案的「原文分类」。实际不成立：空回复串 `empty assistant message` 排在特征表第 1 位、**永远先命中**，走不到兜底；且 L1052-1053 保留 `raw or zh` 双输入（A1 已降为可选）。仍靠第五节接口回归用例做铁约：`_retriable_model_error_kind(EMPTY_REPLY_RAW)` 必为 `empty_reply`。
- **排序是有行为的**：B1 的 `unauthorized` / `invalid api key` / `error code: 401` 三条存在重叠（网关一句 401 可同时含三者），结果完全由表内顺序决定 —— 因此第五节必须保留「遮蔽回归」用例，不跑该组用例不得合并。
- **不可达项**：`Unknown request type` / `Unknown select command` / `No selector available` 平台不会触发（协议只发 `submit_line`/`interrupt`/`permission_response`/`question_response`），不再单独建表，由兜底覆盖。

## 十、追加处置（B-1～B-5，2026-10-19 你定调后实施）

这五条来自本方案落地后的全量文案盘点（原写在《模型空回复催答加强》附录 A/B，已迁入本文档）。它们同属「用户可见文案」域，因此**不新建方案文档**，直接追加到本节：

| 编号 | 你的定调 | 实施落点 | 结果文案 |
|---|---|---|---|
| **B-1** | 修 `turn.py` 异常兜底 | `stream_turn` 的 `except Exception`：`_finalize_turn(…, generic_error)` + `turn_error: generic_error`；原文继续走 `log.exception` 与 `[turn] 轮次失败` 日志 | 模型异常，请稍后重试或切换其它模型 |
| **B-2** | 修，`recent output` 只进日志 | `supervisor.py` 启动退出处：`raise BackendProcessError("会话启动失败，请稍后重试")`，退出码与 oh 输出只留在 `[lifecycle]` 日志行 | 会话启动失败，请稍后重试 |
| **B-3** | 鉴权类统一「尝试切换其它模型」 | `_BAD_KEY_ZH` 改为切换措辞（影响 `invalid/incorrect api key`、`unauthorized`）；`error code: 401` 保留码号 | 模型鉴权失败，请尝试切换其它可用模型 |
| **B-4** | 终态加计数 | 常量 `MODEL_RETRY_EXHAUSTED_HINT` → 函数 `_retry_exhausted_hint(attempt)`；**同时必须窄化催答判据**（见下） | 模型异常，已自动重试 {N} 次仍未响应，请稍后重试 |
| **B-5a** | 按建议改 | `sessions.py` 新增 `_SESSION_STATUS_ZH`（创建中/进行中/已冷却/已关闭），激活失败文案不再外洩枚举值 | 无法激活进行中的会话，请刷新页面后重试 |
| **B-5b** | 按建议改 | `ws.py` SESSION_COLD 帧不再告知内部接口路径，文案与前端一致 | 会话已冷却，正在自动唤醒（从快照重建容器，可能需要数十秒）… |

### B-4 的必要前置（跨方案约束，代码层面已解）

终态句含「模型异常」四个连续字，而它原本就是 `_RETRIABLE_MODEL_ERRORS` 的子串判据 —— 直接加计数会让任何含这四字的文案（包括 B-1 的新兜底句）被误扫成可催答。因此把判据从 `MODEL_ERROR_LABEL`（四字）**换为完整句常量** `_OH_UNEXPECTED_BACKEND_ERROR_ZH`：

```
_OH_UNEXPECTED_BACKEND_ERROR_ZH = "模型异常，请重新发送或尝试切换其它可用模型"
  ├─ _OH_ERROR_PATTERNS[2] 引用它（翻译输出）
  └─ _RETRIABLE_MODEL_ERRORS 引用它（已翻译文本的催答判据）
```

两面引用同一常量，改文案不会失同步；锁住它的用例：
- `test_retriable_kind_uses_full_sentence_marker`（裸标签/终态句/兜底句均不得被判可催答）；
- `test_fallbacks_do_not_match_retriable_table`（平台自产中文文案全部不入催答表）。

### 为什么不新建方案文档

1. 五条改动同一根因（回报文案不可读/漏英文）、同一归属模块（`turn.py` 文案层）、同一验收手段（容器内纯函数用例），拆开反而要重复写背景与验证约束；
2. 它们不改变能力边界，与本文档 A/B 两阶段是同一件事的延伸（A/B 只盖住了 oh 透传与审批卡片，盘点后发现 `str(exc)` 兜底与启动失败 detail 两个同类盲区）；
3. 唯一真正「跨方案」的只有 B-4 的判据窄化，已同步回写到《模型空回复催答加强》的「八、实施结果」，不需要另开一份文档。

## 十一、现存用户可见文案总表（盘点结果，已按上述处置更新）

采集方式：从当前代码 grep + 逐行核对（行号为改动前 HEAD）；评级 **✅ 已达标/已修**｜**➖ 按你决策保持现状**。

### 11.1 模型/网关错误（`_OH_ERROR_PATTERNS` 13 条 + 2 兜底）

| 判据 | 文案 | 评级 |
|---|---|---|
| empty assistant message | 模型未返回内容（空回复） | ✅ |
| unexpected backend error | 模型异常，请重新发送或尝试切换其它可用模型 | ✅ |
| accessdenied.unpurchased | 模型未开通（403），请尝试切换其它可用模型 | ✅ |
| access to model denied | 模型无访问权限，请尝试切换其它可用模型 | ✅ |
| model_not_found | 模型不存在，请尝试切换其它可用模型 | ✅ |
| maximum context length / context_length_exceeded | 对话内容已超出模型上下文上限，请开启新会话继续 | ✅ |
| rate limit / too many requests | 模型调用过于频繁（429），请稍后重试或切换其它模型 | ✅ |
| overloaded | 模型服务当前过载，请稍后重试或切换其它模型 | ✅ |
| invalid / incorrect api key | 模型鉴权失败，请尝试切换其它可用模型 | ✅ B-3 |
| error code: 401 | 模型鉴权失败（401），请尝试切换其它可用模型 | ✅ B-3 |
| error code: 403 | 模型访问被拒绝（403），请尝试切换其它可用模型 | ✅ |
| network error: | 模型响应失败，请尝试切换其它可用模型 | ✅ |
| unauthorized（无码） | 模型鉴权失败，请尝试切换其它可用模型 | ✅ B-3 |
| 兜底·带码 | 模型接口调用失败（HTTP {code}），请稍后重试或切换其它模型 | ✅ |
| 兜底·无码 | 模型响应异常，请稍后重试或切换其它模型 | ✅（与 B-4 终态句的区分不再依赖字面，靠是否带计数） |

### 11.2 空回复与催答链路

| 场景 | 文案 | 评级 |
|---|---|---|
| 催答进行中（空回复） | 模型未返回内容（空回复），正在重试（第 1/2 次）… | ✅ |
| 催答进行中（模型侧异常） | 模型异常，正在重试（第 1/2 次）… | ✅ |
| 催答耗尽终态 | 模型异常，已自动重试 {N} 次仍未响应，请稍后重试 | ✅ B-4 |
| 额度被配为 0（从未重试） | 落回原翻译文案（空回复即「模型未返回内容（空回复）」） | ✅ |
| 催答指令（发模型，不进界面） | 【系统提示，非用户输入】你上一条回复返回为空… | ➖ 非用户文案 |

### 11.3 轮次与会话生命周期

| 场景 | 文案 | 评级 |
|---|---|---|
| 重建首次失败 / 连续失败达上限 | 刷新页面重连后重试；若反复失败请开启新会话 ／ 会话上下文多次重建失败… | ✅ |
| 轮次上限 / 初始化失败 / 无法持久化 / 超时 / 进程退出 | 均已中文且含下一步动作 | ✅ |
| 桥接断开（界面帧） | 会话连接中断，已自动保存进度。请重新发送消息（将自动恢复会话） | ✅ |
| **任意内部异常兜底** | 模型异常，请稍后重试或切换其它模型（原文只进日志） | ✅ B-1 |
| 桥接断开（落库）/ 切模重建失败（落库） | 后端桥接断开：{exc}／模型已保存为 …（{exc}） | ➖ 通道 3，你已决定不改 |
| 审批超时 / 全自动自动作答 | 审批请求超时，已视为拒绝／全自动模式下无用户回复，已自动作答 | ✅ |
| 切模指令用法 | /model 用法：/model <模型名> ／ 未知模型：{name}。可用模型：{known} | ✅ |

### 11.4 审批与权限说明

六条特征映射 + 兜底「该操作需要你确认后才会执行」全部中文；未命中项原文落 `[oh-event]` 日志与告警；卡片 chrome（允许一次/允许本次修改/N:SS 后自动拒绝）本就是中文 → ✅。

### 11.5 REST / WS 接口回报

| 出处 | 处置 |
|---|---|
| `sessions.py:534/1183`（backend_start_failed） | ✅ B-2：detail 不再含 `; recent output:\n…` |
| `ws.py:192`（BackendProcessError → turn_error） | ✅ B-2：异常原文已为中文短句 |
| `sessions.py:1163`（激活状态） | ✅ B-5a：枚举值不再直露 |
| `ws.py:334`（SESSION_COLD） | ✅ B-5b：不再告知内部接口路径 |
| `ws.py:299/312`、`saved_artifacts.py:172/187` | ➖ 通道 3（中文句 + `: {exc}`），你已决定不改 |
| `sessions.py:522`（准入拒绝） | ✅ 已验证文案全中文（`PoolAdmissionError.__init__` 只传 message，不是 tuple repr） |
| `sessions.py:420/424`（注入的 403/503 e2e） | ➖ 仅 `E2E_FAULT_INJECTION=1` 门控，生产不可达 |
| 其余 sessions/ws 回报 | ✅ 已全中文 |

### 11.6 前端 chrome

`frontend` 与 `design-ui-frontend` 同步：WS 关闭码表、准入 code→文案表（按 code 取文案、`message` 原文只入 console）、工具标签 `TOOL_LABELS`/`CATEGORIES` 均已中文；`.ts/.tsx` 全量正则扫描成串英文 UI 文案 **0 条** → ✅。唯一关联风险：`turn.error_message` 直接进消息流（`hooks/useConversation.ts:110`），所以 11.3/11.5 里保持现状的 `{exc}` 尾巴仍会在历史页长期可见。

## 十二、实施结果与提交

- A/B 阶段代码：commit `98e5a81` fix(session): 用户可见英文文案统一中文化。
- 本轮追加改动（B-1～B-5 + 判据窄化）：commit `a6111d6` fix(session): 异常兜底与接口回报文案统一中文；涉及文件：`backend/app/session/turn.py`、`backend/app/session/supervisor.py`、`backend/app/routers/sessions.py`、`backend/app/routers/ws.py`、`backend/tests/test_empty_reply_nudge.py`、`backend/tests/test_user_facing_copy_zh.py`。
- 两份方案文档随单独一次 `docs:` commit 归档；均**未 push**（推送需你明确要求）。
- 验证（均在既有容器内）：`pytest tests -q` → **90 passed**；`docker restart design-agent-backend` 后 `/readyz` 正常、无启动异常；容器内实跑确认鉴权/终态/判据行为均符合上表。
- **仍未验证**：B-1/B-2 的两条异常路径需真实故障才能端到端复现（平台内部异常、oh 启动即退出），本轮仅靠单元级与启动烟雾；【观察项 O1】同样待真实空回复。
- 历史数据不回改：旧 FAILED 轮次的 `error_message` 仍可能是英文。
