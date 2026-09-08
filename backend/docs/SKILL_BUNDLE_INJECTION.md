<!-- 最后更新：2026-09-01 -->
<!-- 适用架构：技能统一由 backend 推送注入（oh-wrapper.sh 已移除） -->

# 技能 Bundle 注入方案（`hyperframes` 报 `Skill not found` 修复）

## 1. 问题现象

`hyperframes`（宣传视频生成）会话启动后，前端收到的第一条工具事件即为失败：

```
start skill   {"name": "hyperframes"}
start bash    {"command": "ls -la /workspaces/video-workspace/62b1e91e"}
end skill     is_error=True   Skill not found: hyperframes
```

特征：

- 失败发生在会话第一个动作（system prompt 要求「优先使用该技能」，模型第一步就加载它）。
- 其余技能（`design-taste-frontend` / `drawio-skill`）同样注入方式却正常。
- 容器内技能目录确实存在、文件齐全，但 oh 仍报找不到技能。

## 2. 根因分析

### 2.1 `hyperframes` 是技能 bundle，不是单个技能

```
skills/
├── design-taste-frontend/      # 标准技能：顶层即有 SKILL.md
│   └── SKILL.md
├── drawio-skill/
│   └── SKILL.md
└── hyperframes/                # bundle：顶层只有 README.md，无 SKILL.md
    ├── README.md
    ├── hyperframes/            # 入口技能（模型调用时使用的名字）
    │   ├── SKILL.md
    │   └── references/
    ├── hyperframes-core/
    ├── media-use/
    └── …（共 23 个一级条目）
```

`hyperframes` 顶层**没有** `SKILL.md`，它是一个技能集合（bundle）：入口技能在下一层
`hyperframes/hyperframes/`，子技能之间通过 `../assets/…`、`../references/…` 这类
相对路径互相引用。

### 2.2 oh 的注册规则：只扫描一层

oh 的 skill 工具以固定结构注册技能，入口约定为：

```
<技能根>/<技能名>/SKILL.md
```

**仅扫描技能根下的一层目录，不递归**。只有当 `SKILL.md` 恰好位于
`<技能根>/<技能名>/` 时，该技能才会进入注册表，模型才能用 `skill` 工具加载它。

### 2.3 注入链路：整体搬运造成层级错位

注入时把整个 `hyperframes/` 目录当作「一个技能」原样搬进容器技能根：

```
/root/.openharness/skills/
└── hyperframes/                 # 整体注入的 bundle
    ├── README.md
    ├── hyperframes/             # 入口技能被多包了一层
    │   ├── SKILL.md             ✗ 位于二级目录，oh 扫描不到
    │   └── references/
    ├── hyperframes-core/        ✗ 同样扫描不到
    └── media-use/               ✗
```

oh 去找 `/root/.openharness/skills/hyperframes/SKILL.md` —— 不存在（实际在
`/root/.openharness/skills/hyperframes/hyperframes/SKILL.md`）。注册表里没有
`hyperframes`，调用即返回 `Skill not found: hyperframes`。

**为什么其它技能没问题**：它们是标准技能，顶层就有 `SKILL.md`，整体搬运后层级恰好正确。

## 3. 解决方案

核心思路：**注入时判断「是不是标准技能」——只有标准技能才整体搬运；bundle 则展开其
一级子项，让每个子项各自成为技能根下的顶层条目。**

判定依据就是「顶层是否存在 `SKILL.md`」，与 oh 的注册规则同源。

> **架构说明**：早期版本存在两条注入链路（backend 的 tar 注入 + 容器内
> `docker/oh-wrapper.sh` 的 `cp`），需同时修复两处。自 `3181e8a`
> 「移除 process 运行时与 oh-wrapper.sh，技能统一 backend 推送注入」起，
> **只剩 backend 一条链路**，因此现在只需改一处。

### 改动位置：`backend/app/pool/skills.py`

函数 `build_skill_tarball()`，把：

```python
            src = source / name
            if not src.is_dir():
                logger.warning("技能源缺失：%s（跳过）", src)
                continue
            tf.add(src, arcname=name)
            packed.append(name)
```

改为：

```python
            src = source / name
            if not src.is_dir():
                logger.warning("技能源缺失：%s（跳过）", src)
                continue
            if (src / "SKILL.md").is_file():
                # 标准技能：整个目录即一个技能
                tf.add(src, arcname=name)
                packed.append(name)
                continue
            # 技能 bundle：展开一级子项（目录/文件各自作为顶层条目）
            children = sorted(src.iterdir())
            for child in children:
                tf.add(child, arcname=child.name)
            packed.append(name)
            logger.info(
                "技能 bundle 展开：%s → %s",
                name, ", ".join(c.name for c in children),
            )
```

### 修复后的布局

```
/root/.openharness/skills/
├── hyperframes/                # 入口技能就位
│   ├── SKILL.md                ✓ 命中 <root>/<skill>/SKILL.md
│   └── references/
├── hyperframes-core/           ✓ 子技能同样就位
├── media-use/                  ✓
└── …
```

## 4. 为什么这样解决有效

1. **布局与扫描规则对齐**：展开后入口 `SKILL.md` 从
   `<根>/hyperframes/hyperframes/SKILL.md` 上移到 `<根>/hyperframes/SKILL.md`，
   正好落在 oh 唯一会扫描的位置，因此被正常注册。
2. **子技能全部可用**：bundle 内约 20 个子技能（`hyperframes-core`、`media-use` 等）
   同时成为技能根下的顶层条目，均可被 `skill` 工具独立加载。
3. **相对引用不被破坏**：`../assets/…`、`../references/…` 等引用都在 bundle 内部，
   整体展开相当于把整棵子树平移到技能根，**目录间相对关系原样保留**
   （子技能 `media-use/` 引用 `../assets` 仍解析到同一个 `assets/`）。
4. **与既有机制同构**：判定条件用的就是 oh 的注册条件（有无顶层 `SKILL.md`），
   标准技能走原路径、行为零变化，bundle 走新路径，两条分支语义清晰、无副作用。

> **为什么不只展开「含 `SKILL.md` 的子目录」**：那样会丢掉 `assets/` 等共享资源目录，
> 导致子技能的 `../assets/…` 引用断裂。整体展开是唯一同时满足
> 「入口就位」与「相对引用完整」的方案。

### 备选方案及未采用的原因

| 方案 | 未采用原因 |
| --- | --- |
| 改 oh 支持递归扫描技能根 | oh 是 pip 安装的第三方包，不可改；递归还会引入命名冲突与启动扫描开销 |
| 在 bundle 顶层补一个 `SKILL.md` | 需额外维护文件、污染源树；子技能仍深一层、`../` 引用依旧失效 |
| 只注入入口技能 `hyperframes/hyperframes` | 丢失全部子技能，入口 `SKILL.md` 对子技能的引用断裂 |
| **展开一级子项（本方案）** | 不改第三方包，布局与 oh 规则一致，子技能齐全且相对引用完整 |

## 5. 注入链路（当前架构）

技能清单由插件注册表解析：

- `app/plugins/registry.py` 的 `COMMON_SKILLS`（当前 `("read-document", "icons")`）
  → **所有会话类型恒注入**，且位于返回清单最前；
- `resolve_skill_names(session_type)`
  → `[COMMON_SKILLS...] + [skill_dir] + [depends_on...]`
- `hyperframes` 会话解析结果：`["read-document", "icons", "hyperframes"]`
- 会话类型未注册时也不影响通用技能：解析失败回退为空业务技能清单，
  `COMMON_SKILLS` 仍会拼在最前。
- 插件 `extra_args` **不含 `--skill`**（只有 `--append-system-prompt`），
  技能完全依赖目录注入，不走命令行参数。

两个调用点，均经 `put_skills()` → `build_skill_tarball()` 注入到
`SKILL_PRIMARY_DIR = /root/.openharness/skills`：

| 调用点 | 场景 | 注入时机 | `clean` |
| --- | --- | --- | --- |
| `app/pool/manager.py`（`acquire`） | 预暖池容器 | `POST /activate` 启动 oh **之前** | `True`（先 exec 清空） |
| `app/runtime/container.py`（`start`） | 一次性会话容器 | `container.start()` **之前** | `False`（镜像已烘焙空目录，天然无残留） |

> 注入必须在 oh 启动前完成：oh 启动时即扫描技能目录，激活后再注入会竞态
> （首轮拿不到技能，且清空步骤可能与 oh 读取并发冲突）。

## 6. 验证结果（实测）

在仓库根目录以 `SKILLS_ROOT=<repo>/skills` 调用
`build_skill_tarball(["read-document", "icons", "hyperframes"])` 解包检查：

```
packed: ['read-document', 'icons', 'hyperframes']
top-level entries: 25
  [-----] assets             ← 共享资源目录（tts-ref / README；图标库已于 2026-09-08 迁出为顶层技能 icons）
  [SKILL] embedded-captions
  [SKILL] faceless-explainer
  [SKILL] figma
  [SKILL] general-video
  [SKILL] hyperframes        ← 入口技能
  [SKILL] hyperframes-animation
  [SKILL] hyperframes-audio
  [SKILL] hyperframes-cli
  [SKILL] hyperframes-core
  [SKILL] hyperframes-creative
  [SKILL] hyperframes-keyframes
  [SKILL] hyperframes-registry
  [SKILL] icons              ← 通用技能（本地 SVG 图标库，6732 个）
  [SKILL] media-use
  [SKILL] motion-graphics
  [SKILL] music-to-video
  [SKILL] pr-to-video
  [SKILL] product-launch-video
  [-----] qwen3-asr          ← 工具目录（README + 脚本，无 SKILL.md）
  [-----] qwen3-tts          ← 工具目录（README + 脚本，无 SKILL.md）
  [SKILL] read-document      ← 通用技能
  [SKILL] remotion-to-hyperframes
  [SKILL] slideshow
  [SKILL] talking-head-recut

hyperframes/SKILL.md  : True   ← 关键：入口就位，修复生效
read-document/SKILL.md: True
icons/SKILL.md        : True   ← 通用技能按标准目录整包注入，未被展开
```

25 个顶层条目中 22 个含 `SKILL.md`（可作为技能注册）；3 个无 `SKILL.md` 的条目
（`assets/`、`qwen3-asr/`、`qwen3-tts/`）是资源/工具目录，oh 扫描时
因找不到 `SKILL.md` 自动跳过，无副作用。

实测开销（2026-09-08，`design-agent-backend` 容器内）：
`["read-document", "icons", "hyperframes"]` → tar 34.8MB，打包 0.63s，
`put_archive` 约 1.1s，合计约 1.7s。

其它验证方式：

- **容器内校验**：`ls /root/.openharness/skills/hyperframes/SKILL.md` 应存在。
- **端到端**：新建 `hyperframes` 会话发起一轮对话，日志应出现
  `end skill is_error=False`，不再有 `Skill not found`。

## 7. 注意事项

- **只需改 `backend/app/pool/skills.py` 一处**；`docker/oh-wrapper.sh` 已在
  `3181e8a` 移除，旧文档中的「两处改动 / 两条链路」说法已不适用于当前架构。
- 新增 bundle 型技能时无需额外适配：判定逻辑自动生效；只需确保其入口子目录名
  与模型调用时使用的技能名一致。
- 注入失败只告警不阻断激活（`manager.py` / `container.py` 均 `except` + `warning`），
  因此技能缺失时 oh 仍会启动——排查时留意日志中的「技能分发失败」。
