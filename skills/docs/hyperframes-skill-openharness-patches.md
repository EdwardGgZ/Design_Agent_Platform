# HyperFrames skill 定制补丁同步指南（Design_Agent_Platform 适配版）

> 用途：本文档记录在**上游 HyperFrames skill** 基础上做的定制（**QwenTTS + QwenASR**），供以后从 hyperframes 的 github 拉取最新版 skill 后，照此重新应用补丁。
>
> 来源：本文档从 OpenHarness_HyperFrames 项目（`docs/hyperframes-skill-openharness-patches.md`）移植，已按本项目 **Design_Agent_Platform** 的目录结构、构建链路与运行方式全面适配（差异映射见 §9）。原项目的提交号（`de72011` / `0b8097b` / `09da8fb` 等）在 OpenHarness_HyperFrames 仓库，此处仅作溯源，不适用于本仓库。

---

## 1. 背景与目录约定

### 1.1 架构：单镜像 + backend 技能打包注入（与原项目的根本差异）

本项目只有**一个后端镜像**（仓库根 `Dockerfile`，多阶段构建，产出 `design-agent-platform:latest`，后端容器与预暖池容器共用），**技能不 bake 进镜像**：

```
仓库根/                          # 构建上下文
├── Dockerfile                   # 单镜像：builder（编译/装包/下载模型）+ runtime
├── docker-compose.yml           # postgres / minio / backend / design-frontend
├── docker-compose-gateway.yml   # 独立 nginx 网关（:80 → 前端 :5175）
├── .env.example
├── backend/                     # FastAPI 会话网关（运行时只读挂载 /opt/design-agent-backend）
├── frontend/                    # 前端 SPA（独立镜像 design-agent-frontend:latest）
├── skills/                      # 技能源（随仓库版本化；compose 只读挂载给 backend 作打包源）
│   ├── hyperframes/             # ← 本文档主角：已打补丁的 HyperFrames skill 集合
│   │   ├── qwen3-tts/           # OpenHarness 自有：克隆脚本（随技能目录打包注入容器）
│   │   ├── qwen3-asr/           # OpenHarness 自有：ASR 服务端参考脚本（不参与容器运行）
│   │   └── assets/tts-ref/      # QwenTTS 参考音频（gitignore 排除，按需自备）
│   ├── design-taste-frontend/
│   ├── drawio-skill/
│   └── docs/                    # 本文档所在
└── nginx/                       # 网关配置
```

技能分发链路（**backend 打包注入**，2026-08-28 重构提交 `1fbe21a` / `3181e8a` 后：无 COPY、无 builtin 目录、**池容器/会话容器不挂载 `/skills`**）：

```
宿主机 ./skills ──compose 只读挂载──▶ backend 容器 /skills（打包源）
                                        │
                     backend pool/skills.py 按 resolve_skill_names 打包
                     （标准技能整目录；bundle 展开一级子项，见 backend/docs/SKILL_BUNDLE_INJECTION.md）
                                        │  （aiodocker put_archive，会话释放时清空）
                                        ▼
                    池/会话容器 /root/.openharness/skills/（oh 实际加载点，镜像已烘焙空目录）
```

> 技能是**热更新**的：改 `skills/` 下的文件即生效（backend 下次打包注入取新内容），无需重建镜像。重建镜像仅在改 Dockerfile / backend 代码时需要。这与原项目「COPY 进镜像 → Dockerfile.fix 补丁层重建」的模式完全不同。

### 1.2 目录角色

| 目录 | 角色 | 处理方式 |
| --- | --- | --- |
| `skills/hyperframes/` | **实际使用**的、已打补丁的 skill 集合（随仓库版本化） | backend 从 `/skills` 打包（put_archive）注入会话容器——hyperframes 是**技能 bundle**（顶层无 SKILL.md），打包时展开一级子项；补丁打在这里 |
| `skills/hyperframes/qwen3-tts/` | OpenHarness 自有脚本目录（`qwen3_tts_clone.py` + README），**位于 hyperframes 技能目录内部**，无 SKILL.md、非独立 skill | 随 bundle 展开注入，容器内路径 `/root/.openharness/skills/qwen3-tts/`（技能根一级），**无需 COPY**；上游同步时不覆盖（见 §2） |
| `skills/hyperframes/qwen3-asr/` | QwenASR 服务端参考脚本（`qwen3_asr_server.py` + README，部署在远端 GPU 机，**不参与容器运行**） | 同上，随技能目录打包注入，仅作部署参考 |
| `skills/hyperframes/assets/` | 运行时资源（`tts-ref/` 参考音频目录 + README）；随 bundle 展开注入（容器内 `/root/.openharness/skills/assets/`） | 上游同步时不覆盖（见 §2）；音频内容经 `.gitignore` 排除、按需自备（文件系统上存在即随打包进入容器） |
| ~~`skills/pptx-to-html/`~~ | ~~pptx→html skill（hyperframes 的技能依赖）~~ | **已移除**（提交 `12d1080`，目录删除 + hyperframes 注册无 `depends_on`；§8 仅存档） |

> 原项目的三套目录（`hyperframes_container_skills/` / `hyperframes_github_skills_latest/` / `hyperframes_github_skills/`）与 `sync_hyperframes_skills.sh` 脚本在本项目**均不存在**；本项目 `skills/hyperframes/` 即唯一工作版本。

### 1.3 会话执行位置与环境变量链路

技能实际运行在 **warm_pool 池容器**（默认 `SESSION_RUNTIME=warm_pool`，backend 经 aiodocker 创建，labels `oh.pool=warm`）内的 `oh` 进程中：

```
.env ──▶ docker-compose.yml backend(environment) ──▶ backend 进程 os.environ
   ├─ warm_pool（默认）：pool manager 创建池容器 → env_list 前缀透传（§10.2 已落地）
   │     └─ 池容器内 oh 进程 → skill 脚本（经 put_archive 注入 /root/.openharness/skills/）
   └─ docker 一次性模式：runtime/container.py 按 _ENV_PASSTHROUGH_PREFIXES 透传
```

---

## 2. 上游同步工作流

本项目暂无自动同步脚本（原项目的 `sync_hyperframes_skills.sh` 未随迁）。每次 hyperframes 上游发布新版 skill 时：

1. **拉取上游最新**：手动拉取（`npx skills add heygen-com/hyperframes` 或 clone github 仓库的 `skills/` 目录）到临时目录，与 `skills/hyperframes/` 比对确认 skill 集合变化。
2. **覆盖时排除自有目录**：先删后拷必须**排除三个 OpenHarness 自有子目录** `qwen3-tts/` / `qwen3-asr/` / `assets/`（只镜像上游 skill 集合）：

   ```bash
   find skills/hyperframes -mindepth 1 -maxdepth 1 \
     ! -name 'qwen3-tts' ! -name 'qwen3-asr' ! -name 'assets' -exec rm -rf {} +
   cp -a <上游skills>/. skills/hyperframes/
   ```

3. **重新应用补丁**：按本文档 §3（QwenTTS）、§15（QwenASR）逐文件打回。补丁判据：文件内容含 `qwen` / `QWENTTS` / `QWENASR` 的才是 OpenHarness 定制（须手动打回）；其余 HeyGen/ElevenLabs/Kokoro/BGM/SFX 逻辑是上游自带。
4. **同步配置**：按 §5 核对 `.env.example` / `docker-compose.yml`。
5. **验证**：按 §6（全部在容器内执行，遵守「测试仅在已有镜像内跑」的项目规则）。
6. **无需重建镜像**：技能经 backend 打包注入热更新；仅当 Dockerfile/backend 变化时才重建 `design-agent-platform:latest`。

---

## 3. 补丁一：QwenTTS（本地 TTS，最高优先级 provider）

### 3.1 意图与根因

把本地 QwenTTS 服务集成为**最高优先级** TTS provider，修复"容器只会回退 Kokoro"的问题。

**根因**（来自 OpenHarness_HyperFrames 提交 `de72011` 说明）：

1. 旧版 QwenTTS 仅 vendored 在 `product-launch-video` / `pr-to-video` / `faceless-explainer` 三个 per-skill `audio.mjs` 中；`general-video` 等走 `npx hyperframes tts`（Kokoro-only CLI）的工作流**从不查询 QwenTTS**。
2. `QWENTTS_URL=http://localhost:8091` 是容器自身 loopback，GPU 机器上的 QwenTTS 服务不可达，导致 QwenTTS 感知的技能也静默失败、回退 Kokoro。

**解法**：在**唯一共享 TTS 库** `media-use/audio/scripts/lib/tts.mjs` 中加一处 QwenTTS 分支，即覆盖全部视频工作流；设 `QWENTTS_URL` 时优先于 HeyGen / ElevenLabs / Kokoro。

> **调用方式（克隆脚本）**：部署模型固定为 `Qwen/Qwen3-TTS-12Hz-1.7B-Base`（声音克隆，无预置音色；HF 模型名或本地挂载路径 serve 均可——脚本默认不发送 `model` 字段，不受 served name 校验影响）。`synthesizeQwenTTS` 不直连 `/v1/audio/speech` 的 speech/chat 双模式，改为调用声音克隆脚本 `qwen3_tts_clone.py`（源码在 `skills/hyperframes/qwen3-tts/`，**随 hyperframes bundle 展开经 backend put_archive 注入容器**，容器内路径 `/root/.openharness/skills/qwen3-tts/qwen3_tts_clone.py`，见 §3.7）：脚本把 `$QWENTTS_REF_AUDIO` 上传一次到 `/v1/audio/voices`（音色名按音频内容 hash 生成、幂等），之后每句按音色名合成，参考特征只计算一次、跨调用复用。未配置参考音频/转写文本时**直接抛错**（Base-only 部署无预置音色可回退）；`QWENTTS_MODE` / `QWENTTS_INSTRUCTIONS` 随 speech/chat 双模式一并废弃。

### 3.2 涉及文件

| 文件（路径相对 `skills/hyperframes/`） | 补丁性质 |
| --- | --- |
| `media-use/audio/scripts/lib/tts.mjs` | **核心**：注入 QwenTTS provider（检测/选择/voice/克隆脚本合成）+ QwenASR 转写分支（§15） |
| `media-use/audio/scripts/audio.mjs` | 注释标注 QwenTTS 优先级（代码靠 import tts.mjs 间接支持） |
| `media-use/SKILL.md` | provider 文档（description + voice 行） |
| `media-use/references/audio.md` | audio engine 说明，TTS exception 注记 |
| `media-use/references/setup-providers.md` | provider 安装表，voice 行加 QwenTTS 首位 |
| `media-use/audio/references/tts.md` | QwenTTS 详细参考节 |
| `qwen3-tts/qwen3_tts_clone.py` | 声音克隆脚本本体（OpenHarness 自有子目录，随 bundle 展开注入容器，**非 skill 文件**，上游同步不覆盖） |

> 本项目**无需**原项目的 `Dockerfile.fix` COPY + venv 装 `httpx` 两步：脚本随技能目录打包注入即得，且 `httpx` 已在镜像 `/opt/venv`（Dockerfile builder 阶段 `"httpx>=0.27.0,<0.28"`）。

### 3.3 `media-use/audio/scripts/lib/tts.mjs` — 注入 QwenTTS provider（6 处）

> 上游的 `tts.mjs` 自带 HeyGen / ElevenLabs / Kokoro / transcribe 等基础设施。OpenHarness 在其上插入下面 6 处 QwenTTS 片段。若上游新版函数名/结构变化，按"意图"在对应位置适配。

**注入点 ① — 文件顶部 provider chain 注释**：在 provider 列表最前面加 QwenTTS 第 1 条（原上游第 1 条 HeyGen 顺延为第 2）：

```js
//   1. QwenTTS (local)    — $QWENTTS_URL (highest priority when set). Voice clone
//        via qwen3_tts_clone.py (vLLM-Omni Base model: uploads $QWENTTS_REF_AUDIO
//        once to /v1/audio/voices, then reuses the cached voice for every call).
//        No word timings → caller transcribes.
```

**注入点 ② — `qwenttsAvailable()` 检测函数**（与 `heygenAvailable` 等并列）：

```js
export function qwenttsAvailable() {
  return !!process.env.QWENTTS_URL;
}
```

**注入点 ③ — `pickProvider()` 把 QwenTTS 设为链首**：

- 校验白名单加 `"qwentts"`；
- 加 `provider=qwentts` 但未设 `QWENTTS_URL` / `QWENTTS_REF_AUDIO` 的校验（Base 克隆必须有参考音频，缺则**报错**而非静默回退）；
- 自动选择链首加 `qwenttsAvailable() ? "qwentts" :`。

```js
// First available provider wins; an explicit choice is honored (and validated).
// Chain: QwenTTS (local, $QWENTTS_URL) → HeyGen → ElevenLabs → Kokoro (always).
export function pickProvider(userProvider) {
  if (userProvider) {
    if (!["qwentts", "heygen", "elevenlabs", "kokoro"].includes(userProvider))
      throw new Error(`invalid provider "${userProvider}" (qwentts | heygen | elevenlabs | kokoro)`);
    if (userProvider === "qwentts" && !qwenttsAvailable())
      throw new Error("provider=qwentts but $QWENTTS_URL is not set");
    if (userProvider === "qwentts" && !process.env.QWENTTS_REF_AUDIO)
      throw new Error("provider=qwentts but $QWENTTS_REF_AUDIO is not set (Base voice clone needs a reference audio)");
    if (userProvider === "heygen" && !heygenAvailable())
      throw new Error(
        "provider=heygen but no HeyGen credentials (set $HEYGEN_API_KEY or run `hyperframes auth login`)",
      );
    if (userProvider === "elevenlabs" && !process.env.ELEVENLABS_API_KEY)
      throw new Error("provider=elevenlabs but $ELEVENLABS_API_KEY is not set");
    return userProvider;
  }
  return qwenttsAvailable()
    ? "qwentts"
    : heygenAvailable()
      ? "heygen"
      : elevenlabsAvailable()
        ? "elevenlabs"
        : "kokoro";
}
```

**注入点 ④ — `resolveVoiceId()` 加 qwentts 分支**（返回 `QWENTTS_VOICE`；未设则返回 `null`，由克隆脚本按参考音频内容 hash 自动生成稳定音色名 `clone_<sha1>`）：

```js
  // Voice name optional for qwentts: the clone script derives a stable
  // content-hash name (clone_<sha1>) from $QWENTTS_REF_AUDIO when unset.
  if (provider === "qwentts") return process.env.QWENTTS_VOICE || null;
```

**注入点 ⑤ — `synthesizeOne()` 加 qwentts 分发**（在 heygen 分支之前）：

```js
  if (provider === "qwentts") return synthesizeQwenTTS({ text, voiceId, lang, wavAbs });
```

**注入点 ⑥ — `synthesizeQwenTTS()` 实现 + `QWENTTS_LANG_FULL_NAME` 常量**：

- 不直连 HTTP，而是 spawn 声音克隆脚本 `qwen3_tts_clone.py`（upload 模式）：脚本内部先 `GET /v1/audio/voices` 幂等检查，音色未上传时 `POST /v1/audio/voices` 上传 `$QWENTTS_REF_AUDIO` + `$QWENTTS_REF_TEXT`，再按音色名调 `/v1/audio/speech` 合成；音色名按音频内容 SHA1 生成，**同一参考音频跨句/跨进程/跨会话自动复用**，参考特征只计算一次；
- 每句合成到临时目录（脚本输出 `001.wav`），再经 `transcodeToWav` 归一化为 44.1k 单声道 wav；
- **配置缺失（无 `QWENTTS_REF_AUDIO` / `QWENTTS_REF_TEXT`）直接抛错**（Base-only 部署无预置音色可用，静默回退只会产出错误音色，宁可 fail-fast）；**运行期失败（服务不可达/合成失败/超时）仍优雅返回 `{ok:false}`，不写半成品**（保留修复根因 2 的关键语义）。

```js
// QwenTTS (local, vLLM-Omni Qwen3-TTS Base voice clone) — highest-priority
// provider when $QWENTTS_URL is set. Delegates to qwen3_tts_clone.py (upload
// mode): the script uploads $QWENTTS_REF_AUDIO + $QWENTTS_REF_TEXT once to
// /v1/audio/voices (idempotent, content-hash voice name) and synthesizes each
// sentence via the cached voice — reference features are computed once and
// reused across calls. Output normalized to 44.1k mono wav via transcodeToWav
// (same path as the HeyGen mp3). No word timestamps → caller transcribes.
// Missing REF_AUDIO/REF_TEXT throws (misconfiguration, Base-only deployment
// has no fallback voice); runtime failures return { ok:false }.
const QWENTTS_LANG_FULL_NAME = {
  en: "English", zh: "Chinese", ja: "Japanese", ko: "Korean", de: "German",
  fr: "French", ru: "Russian", pt: "Portuguese", es: "Spanish", it: "Italian",
};

// 本项目：hyperframes 技能 bundle 展开注入（backend put_archive），脚本位于
// 容器技能根一级（/root/.openharness/skills/qwen3-tts/），不烧进镜像。
const QWENTTS_CLONE_SCRIPT_DEFAULT = "/root/.openharness/skills/qwen3-tts/qwen3_tts_clone.py";

async function synthesizeQwenTTS({ text, voiceId, lang, wavAbs }) {
  const apiBase = (process.env.QWENTTS_URL || "").replace(/\/+$/, "");
  const refAudio = process.env.QWENTTS_REF_AUDIO;
  const refText = process.env.QWENTTS_REF_TEXT;
  const script = process.env.QWENTTS_CLONE_SCRIPT || QWENTTS_CLONE_SCRIPT_DEFAULT;
  if (!refAudio)
    throw new Error(
      "QwenTTS voice clone: $QWENTTS_REF_AUDIO is not set (Base model has no built-in voices)",
    );
  if (!refText)
    throw new Error(
      "QwenTTS voice clone: $QWENTTS_REF_TEXT is not set (ICL clone needs the reference transcript)",
    );
  const outDir = mkdtempSync(join(tmpdir(), "qwentts-"));
  try {
    const cloneArgs = [
      script,
      "--api-base", apiBase,
      "--ref-audio", refAudio,
      "--ref-text", refText,
      "--text", text,
      "--output-dir", outDir,
    ];
    if (voiceId) cloneArgs.push("--voice-name", voiceId);
    // language omitted for en (server Auto-detects); non-en mapped to full name.
    const language = QWENTTS_LANG_FULL_NAME[lang];
    if (language && lang !== "en") cloneArgs.push("--language", language);
    const { cmd, args } = pythonInvocation(cloneArgs);
    const r = spawnSync(cmd, args, { stdio: "ignore", timeout: 600_000 });
    if (r.status !== 0) return { ok: false, words: null };
    const wav = join(outDir, "001.wav");
    if (!existsSync(wav)) return { ok: false, words: null };
    if (!transcodeToWav(readFileSync(wav), wavAbs)) return { ok: false, words: null };
    return { ok: true, words: null };
  } catch {
    return { ok: false, words: null };
  } finally {
    rmSync(outDir, { recursive: true, force: true });
  }
}
```

> `synthesizeQwenTTS` 依赖同文件已有的 `transcodeToWav`（上游基础设施，把任意音频字节 ffmpeg 成 44.1k 单声道 wav）、顶部已有的命名导入 `spawnSync` / `mkdtempSync` / `readFileSync` / `rmSync` / `existsSync` / `tmpdir` / `join`，以及 `./python.mjs` 的 `pythonInvocation`（跨平台 python3 解析，ElevenLabs 分支同型用法；本项目容器内命中 PATH 最前的 `/opt/venv/bin/python3`，即已装 `httpx` 的 venv）。若上游版本缺失这些 import 再按名补。
>
> **路径迁移史（2026-09-01 两步落地，OpenSpec `sync-hyperframes-upstream-2026-08`）**：`skills/hyperframes/media-use/audio/scripts/lib/tts.mjs` 中 `QWENTTS_CLONE_SCRIPT_DEFAULT` 历经 `/skills/hyperframes/qwen3-tts/qwen3_tts_clone.py`（§10.1，池容器挂载时代）→ `/root/.openharness/skills/hyperframes/qwen3-tts/qwen3_tts_clone.py`（分发重构后整目录注入时代）→ **上文新值 `/root/.openharness/skills/qwen3-tts/qwen3_tts_clone.py`**（bundle 展开注入，后端提交 `93d3519`，脚本位于容器技能根一级）。

### 3.4 `media-use/audio/scripts/audio.mjs` — 注释标注（2 处）

`audio.mjs` 是共享音频引擎，本身不直接写 QwenTTS，靠 `import { pickProvider, resolveVoiceId, synthesizeOne, ... } from "./lib/tts.mjs"` 间接支持。只需在**顶部注释**里把 QwenTTS 标进 provider chain：

注入点 ① — switch 说明里加 TTS exception：

```js
// The three capabilities degrade on ONE switch — whether HeyGen is configured
// (credential present, NOT the CLI). This mirrors the table in ../SKILL.md:
// (TTS exception: QwenTTS, when $QWENTTS_URL is set, wins regardless of the switch.)
```

注入点 ② — TTS chain 注释把 QwenTTS 放首位：

```js
//   TTS : QwenTTS → HeyGen REST → ElevenLabs → Kokoro (CLI)
```

### 3.5 `SKILL.md` 等 — provider 文档（分布在 4 处）

确保以下 4 处存在（上游 2026-07-28 版把 SKILL.md 里的 audio engine 详情移到了 `references/audio.md`，provider 安装表移到了 `references/setup-providers.md`）：

- `media-use/SKILL.md` 的 `description` frontmatter 含 `QwenTTS local`：

  > `... produce voiceover (multi-provider TTS: QwenTTS local / HeyGen / ElevenLabs / Kokoro), transcription ...`
  >
- `media-use/SKILL.md` resolve 类型表的 `voice` 行把 QwenTTS 放首位：

  > `TTS voiceover (local **QwenTTS** when `$QWENTTS_URL` set, highest priority; HeyGen free-usage path; optional local Kokoro)`
  >
- `media-use/references/audio.md`（audio engine 说明所在地）加 TTS exception 条目：

  > - **TTS exception**: QwenTTS, when `$QWENTTS_URL` is set, wins regardless of the HeyGen switch (it sits above HeyGen in `pickProvider`) — local vLLM-Omni voice clone, no cloud dependency. See `audio/references/tts.md`.
  >
- `media-use/references/setup-providers.md` 的 provider 能力表 `voice` 行把 QwenTTS 放首位（写法同 SKILL.md voice 行，附 `see audio/references/tts.md`）。

### 3.6 `media-use/audio/references/tts.md` — QwenTTS 参考节（完整）

上游 `tts.md` 不会有 QwenTTS 节（QwenTTS 是 OpenHarness 本地服务）。需在 `tts.md` 里保留以下内容：

**(a) Provider chain 表加 QwenTTS 第 1 行**：

```markdown
| 1     | QwenTTS (local)   | `$QWENTTS_URL` set                          | Voice clone from `$QWENTTS_REF_AUDIO` (auto-named `clone_<hash>`) | No                                        | ffmpeg → wav 44.1k   |
```

**(b) 整节 `## QwenTTS (local deployment)`**（插入位置：在 HeyGen 节之后、`## When to use which provider` 之前）：

```markdown
## QwenTTS (local deployment)

When `$QWENTTS_URL` is set (e.g. `http://<gpu-host>:8091`), QwenTTS becomes the highest-priority provider. Served via vLLM-Omni with the `Qwen/Qwen3-TTS-12Hz-1.7B-Base` voice-clone model; synthesis is delegated to the clone script `qwen3_tts_clone.py` (injected into every session container by backend put_archive at `/root/.openharness/skills/qwen3-tts/qwen3_tts_clone.py`).

### How it works (voice clone via script)

1. The script uploads `$QWENTTS_REF_AUDIO` + `$QWENTTS_REF_TEXT` once to `/v1/audio/voices` (idempotent — the voice name is a SHA1 of the audio content, so the same reference audio is reused across sentences, processes and sessions without re-uploading or re-computing reference features).
2. Each sentence is then synthesized via `/v1/audio/speech` with `voice=<name>` — no audio payload, no feature recompute (server-side speaker cache).
3. Output wav is normalized to 44.1kHz mono via ffmpeg.

### Environment variables

| Variable                | Required | Default                                              | Description                                     |
| ----------------------- | -------- | ---------------------------------------------------- | ----------------------------------------------- |
| `QWENTTS_URL`           | Yes      | —                                                    | Service base URL (e.g. `http://<gpu-host>:8091`)  |
| `QWENTTS_REF_AUDIO`     | Yes      | —                                                    | Reference audio path inside the container (wav/mp3/flac/ogg, 1–30s) |
| `QWENTTS_REF_TEXT`      | Yes      | —                                                    | Transcript of the reference audio (ICL clone)   |
| `QWENTTS_VOICE`         | No       | content-hash `clone_<sha1>`                          | Explicit voice name override (rarely needed)    |
| `QWENTTS_CLONE_SCRIPT`  | No       | `/root/.openharness/skills/qwen3-tts/qwen3_tts_clone.py` | Clone script path override          |

### Notes

- The server must be serving the **Base** model variant (`Qwen/Qwen3-TTS-12Hz-1.7B-Base`); it has **no built-in voices** — a reference audio is mandatory. Missing `QWENTTS_REF_AUDIO`/`QWENTTS_REF_TEXT` throws immediately (misconfiguration); runtime failures (server unreachable, synthesis error) fall back gracefully with `{ok:false}`.
- Serving from a **local mounted path** (e.g. a ModelScope download dir named `Qwen3-TTS-12Hz-1___7B-Base`) works as-is: the clone script omits the `model` field by default, so the served model name is never checked — no `--served-model-name` needed.
- All output is normalized to WAV 44.1kHz mono via ffmpeg (QwenTTS may output 24kHz PCM natively).
- `language` is omitted by default (server Auto-detects); when `--lang` is non-English, mapped to full name (e.g. `zh` → `"Chinese"`). Supported: Auto, Chinese, English, Japanese, Korean, German, French, Russian, Portuguese, Spanish, Italian.
- QwenTTS does not return word timestamps — chain `transcribe` after for caption data (QwenASR preferred when `$QWENASR_URL` is set, see §15).
- Uploaded voices persist server-side (default `~/.cache/vllm-omni/speakers`); list via `GET /v1/audio/voices`, delete via `DELETE /v1/audio/voices/<name>`.
- When `QWENTTS_URL` is unset, the provider chain falls through to HeyGen → ElevenLabs → Kokoro.
```

**(c) `## When to use which provider` 表加 QwenTTS 行**：

```markdown
| Self-hosted / local-first TTS, no cloud dependency         | **QwenTTS** (`$QWENTTS_URL`)                        |
```

> **路径迁移（2026-09-01 已落地，OpenSpec `sync-hyperframes-upstream-2026-08` 任务 6.2）**：`tts.md` 中两处路径为上文新值 `/root/.openharness/skills/qwen3-tts/`（bundle 展开注入后脚本位于技能根一级；此前为 `/skills/hyperframes/qwen3-tts/` → `/root/.openharness/skills/hyperframes/qwen3-tts/` 两代旧值）。

### 3.7 克隆脚本进容器（本项目：随技能 bundle 展开注入，无需 COPY）

原项目把脚本单独 `COPY` 到 `/opt/qwen3-tts-script/` 并给 venv 装 `httpx`。本项目两步都**不需要**：

- 脚本住 `skills/hyperframes/qwen3-tts/`（hyperframes bundle 的一级子目录）。hyperframes 顶层无 `SKILL.md`（入口在 `hyperframes/hyperframes/`），backend `pool/skills.py::build_skill_tarball` 按 bundle 展开注入：一级子项各自成为容器技能根 `/root/.openharness/skills/` 的顶层条目（含无 SKILL.md 的 `qwen3-tts/` / `qwen3-asr/` / `assets/`），默认路径 `/root/.openharness/skills/qwen3-tts/qwen3_tts_clone.py`（§3.3 注入点⑥）。技能改动随打包热更新（backend 下次注入取新内容），无需重建镜像。详见 `backend/docs/SKILL_BUNDLE_INJECTION.md`。
- `httpx` 已在镜像 `/opt/venv`（Dockerfile builder：`"httpx>=0.27.0,<0.28"`），且 `PATH` 最前即 `/opt/venv/bin`，`pythonInvocation` 命中的 python 开箱可用。

参考音频不进镜像：必须放 `skills/hyperframes/assets/tts-ref/`（bundle 展开后容器内路径 `/root/.openharness/skills/assets/tts-ref/...`，**零额外配置**；音频内容经 `.gitignore` 排除不入库，但文件系统上存在即可随打包进入容器）。**注意**：compose 的 `/opt/tts-ref` 挂载与 `QWENTTS_REF_AUDIO_HOST_DIR`（仓库外音频覆盖，见 §5.3）对池容器**已失效**——池容器不挂该卷，backend 打包源仅为自身 `/skills`，仓库外音频无法进入技能运行环境。

---

## 4. 补丁二（保留 build 兜底）：build 时预装 bundled chrome

> 本项目 `Dockerfile` **已内建**该兜底（builder 阶段），无需再打补丁，此处仅记录现状与意图。

**意图**：模型第一次运行 skill 时常常没读文档就先跑 `doctor`/`ensure`。`ensure`/`doctor` 只认 bundled chrome（`~/.cache/hyperframes/chrome/`），**不读 `PRODUCER_HEADLESS_SHELL_PATH`**；镜像若没预装，`ensure` 会去下载 ~150MB pinned chrome，容器网络慢时**卡在下载**。把下载移到 build 时一次性完成，运行时 `ensure` 即 find 到、no-op。

本项目现状（[Dockerfile](../../Dockerfile) builder 阶段）：

```dockerfile
# ── Hyperframes bundled Chrome（ensure 触发下载，约 150MB）──
ENV HYPERFRAMES_NO_AUTO_INSTALL=0
RUN npx hyperframes browser ensure
ENV HYPERFRAMES_NO_AUTO_INSTALL=1
```

runtime 阶段另有两套 chrome 互不干扰：

- `render` 用运行时预配置的 `PRODUCER_HEADLESS_SHELL_PATH` / `CHROME_HEADLESS_BIN`（均指 `/opt/chrome-headless-shell-linux64/chrome-headless-shell`，Dockerfile ENV + compose 双重设置）；
- `doctor`/`ensure` 走的 bundled chrome 在 build 时预装（builder `~/.cache/hyperframes/` COPY 进 runtime 镜像）。

升级 `hyperframes` npm 版本后需重新构建镜像（pinned chrome 版本可能变；`ensure` 幂等，不升级时 no-op）。

---

## 5. 构建与运行配置

### 5.1 镜像 tag

本项目统一 `design-agent-platform:latest`（后端容器与预暖池容器共用：`docker-compose.yml` 的 `image` 与 `SESSION_IMAGE` 默认值、`backend/app/config.py` 的 `session_image` 均为该 tag），无原项目的四段式版本 tag（`v0.1.9_v0.7.77_v1.5_v2.1`）体系。技能不进镜像，改 skill **不需要**重建镜像；重建仅发生在 Dockerfile / backend 代码变化时：

```bash
docker build -t design-agent-platform:latest .
```

### 5.2 `.env.example` — Qwen 语音服务变量（2026-08-20 已加）

`.env` 被 `.gitignore` 忽略，变量需在部署环境单独配置。**推荐路径为 backend put_archive 注入后的容器内路径**（池/会话容器不挂 `/skills`，见 §1.1；`.env.example` 实际文件的注释随 OpenSpec `sync-hyperframes-upstream-2026-08` 任务 4.3 更新）：

```bash
# ---- Qwen 语音服务（可选，hyperframes 技能）----
# QwenTTS 本地声音克隆 TTS（设 QWENTTS_URL 即为最高优先级 provider；
# 不设则回退 HeyGen → ElevenLabs → Kokoro）。部署参考见
# skills/hyperframes/qwen3-tts/README.md。
#QWENTTS_URL=http://<gpu-host>:8091
# 参考音频（容器内路径）。必须放 skills/hyperframes/assets/tts-ref/ 下并使用
# /root/.openharness/skills/assets/... 路径（hyperframes bundle 展开注入后
# assets/ 位于容器技能根一级，零额外配置；仓库外音频无法进入技能运行环境，见 §3.7）：
#QWENTTS_REF_AUDIO=/root/.openharness/skills/assets/tts-ref/reference.wav
#QWENTTS_REF_TEXT=参考音频的转写文本（1~30s 音频）
#QWENTTS_VOICE=
#QWENTTS_CLONE_SCRIPT=
# QwenASR 远端转写（设 QWENASR_URL 即为最高优先级转写引擎，带词级时间戳；
# 不设则回退本地 whisper 链）。部署参考见 skills/hyperframes/qwen3-asr/README.md。
#QWENASR_URL=http://<gpu-host>:8092
#QWENASR_MODEL=
#QWENASR_TRANSCRIBE_PATH=/transcribe
#QWENASR_TIMEOUT_MS=600000
```

### 5.3 `docker-compose.yml` — backend 服务透传（2026-08-20 已加）

backend 是环境变量的**中转站**（真正消费者是它创建的池容器/会话容器），`environment` 加：

```yaml
      # Qwen 语音服务（可选）：QwenTTS 克隆 TTS / QwenASR 远端转写。
      # 经 backend 进程透传给会话容器（见 skills/docs/hyperframes-skill-openharness-patches.md §5.3）。
      - QWENTTS_URL=${QWENTTS_URL:-}
      - QWENTTS_REF_AUDIO=${QWENTTS_REF_AUDIO:-}
      - QWENTTS_REF_TEXT=${QWENTTS_REF_TEXT:-}
      - QWENTTS_VOICE=${QWENTTS_VOICE:-}
      - QWENTTS_CLONE_SCRIPT=${QWENTTS_CLONE_SCRIPT:-}
      - QWENASR_URL=${QWENASR_URL:-}
      - QWENASR_MODEL=${QWENASR_MODEL:-}
      - QWENASR_TRANSCRIBE_PATH=${QWENASR_TRANSCRIBE_PATH:-}
      - QWENASR_TIMEOUT_MS=${QWENASR_TIMEOUT_MS:-}
```

`volumes` 的参考音频挂载（backend 服务，`/opt/tts-ref`）——**历史遗留，对技能运行环境已失效**（2026-08-28 分发重构后池容器不挂该卷，backend 也仅作为打包源读取自身 `/skills`；参考音频须放 `skills/hyperframes/assets/tts-ref/` 随 bundle 展开注入，见 §3.7）：

```yaml
      # QwenTTS 参考音频（只读）：历史遗留挂载。分发重构后技能运行环境不可见此卷，
      # 参考音频请放 skills/hyperframes/assets/tts-ref/（随 hyperframes bundle
      # 展开注入，容器内路径 /root/.openharness/skills/assets/tts-ref/...）。
      # QWENTTS_REF_AUDIO_HOST_DIR 已无实际作用，清理待后续变更。
      - ${QWENTTS_REF_AUDIO_HOST_DIR:-./skills/hyperframes/assets/tts-ref}:/opt/tts-ref:ro
```

> **backend 透传链路（§10.2 已落地）**：backend 进程 `os.environ` 的 Qwen 变量已由两处透传到技能运行处——
>
> 1. `backend/app/pool/manager.py::_create_container`：`env_list` 前缀扫描 `os.environ`，`QWENTTS_*` / `QWENASR_*` 原样透传（含空值）。
> 2. `backend/app/runtime/container.py::_ENV_PASSTHROUGH_PREFIXES`：含 `"QWENTTS_"` 与 `"QWENASR_"`（docker 一次性会话容器模式）。
>
> 参考音频**无需也无法**额外 bind：唯一可行方式是放 `skills/hyperframes/assets/tts-ref/`（backend 打包源内），随 bundle 展开注入后经 `/root/.openharness/skills/assets/tts-ref/...` 路径可见。仓库外音频（`QWENTTS_REF_AUDIO_HOST_DIR`）机制已失效。

---

## 6. 验证

> 项目规则：**所有测试/验证命令一律在已有 Docker 镜像内执行**（docker exec），不在宿主机直接跑。

### 6.1 静态（backend 容器内有 /skills 挂载与 node/python）

```bash
# tts.mjs / audio.mjs 语法
docker exec design-agent-backend node --check /skills/hyperframes/media-use/audio/scripts/lib/tts.mjs
docker exec design-agent-backend node --check /skills/hyperframes/media-use/audio/scripts/audio.mjs

# QwenTTS 注入点计数（tts.mjs 应 ≥ 20 处 qwentts，含 QwenASR 分支后当前为 ~31）
docker exec design-agent-backend grep -c -i qwentts /skills/hyperframes/media-use/audio/scripts/lib/tts.mjs

# QwenASR 补丁命中文件数（应命中 12 个：7 文档 + 3 补丁脚本 + 共享客户端 + qwen3-asr/README）
docker exec design-agent-backend sh -c 'grep -ril qwenasr /skills/hyperframes/ | wc -l'

# 克隆脚本本体语法（backend 容器 python 即 /opt/venv/bin/python，含 httpx；
# /skills 为只读挂载，py_compile 若因写 __pycache__ 失败则改用 ast.parse 替代）
docker exec design-agent-backend python -m py_compile /skills/hyperframes/qwen3-tts/qwen3_tts_clone.py
docker exec design-agent-backend python -c "import ast; ast.parse(open('/skills/hyperframes/qwen3-tts/qwen3_tts_clone.py').read())"
```

### 6.2 运行时（池容器 = 技能实际运行处；技能经 backend put_archive 注入，容器不挂 /skills）

```bash
# 找池容器（manager 创建，label oh.pool=warm；技能在会话激活时注入、释放时清空，
# 需有激活中的会话才有注入内容）
docker ps --filter label=oh.pool

# 技能已注入 oh 加载目录、克隆脚本可见（put_archive 注入结果）
docker exec <pool> ls /root/.openharness/skills/qwen3-tts/qwen3_tts_clone.py
docker exec <pool> ls /root/.openharness/skills/media-use/audio/scripts/lib/tts.mjs
docker exec <pool> grep -c qwentts /root/.openharness/skills/media-use/audio/scripts/lib/tts.mjs

# 环境变量已透传（§10.2 已落地）
docker exec <pool> sh -c 'echo "$QWENTTS_URL / $QWENASR_URL"'

# 参考音频已就位（随 bundle 展开注入，技能根一级路径）
docker exec <pool> sh -c 'ls "$QWENTTS_REF_AUDIO" && echo "$QWENTTS_REF_TEXT" | head -c 60'

# 单句克隆冒烟（需 QwenTTS 服务在线；首次上传音色，第二次起应明显变快）
docker exec <pool> /opt/venv/bin/python /root/.openharness/skills/qwen3-tts/qwen3_tts_clone.py \
  --api-base "$QWENTTS_URL" --ref-audio "$QWENTTS_REF_AUDIO" --ref-text "$QWENTTS_REF_TEXT" \
  --text "克隆链路冒烟测试。" --output-dir /tmp/qwentts-smoke

# bundled chrome 已预装（build 时 ensure 烧进镜像，运行时 ensure 应秒级 no-op）
docker exec <pool> ls /root/.cache/hyperframes/chrome/
docker exec <pool> timeout 30 npx hyperframes browser ensure 2>&1 | tail -3
```

### 6.3 compose 配置自检

```bash
docker compose config | grep -E 'QWENTTS|QWENASR|tts-ref'
```

---

## 7. 上游自带变化（拉新版即得，**勿手动重复**）

- `faceless-explainer` 的 `agents/`、`phases/`、`style-presets/` 大量删除/重构。
- 各工作流（`faceless-explainer` / `pr-to-video` / `product-launch-video`）的 per-skill `scripts/audio.mjs` 从"各自 vendored TTS 逻辑"改为"调用共享引擎的薄适配器"。
- 共享引擎组件：`media-use/audio/scripts/audio.mjs`、`media-use/audio/scripts/lib/{heygen,bgm,sfx}.mjs` 等（HeyGen/BGM/SFX 主体逻辑，**不含 QwenTTS**）。
- `references/bgm.md`、`references/sfx.md` 等 BGM/SFX 文档。
- 上游 `hyperframes-media` → `media-use` 重命名（共享 TTS 库在 `media-use/audio/scripts/lib/tts.mjs`）。

> 判据：文件内容含 `qwen` / `QWENTTS` / `QWENASR` 的才是 OpenHarness 定制（须手动打回）；其余是上游自带。

---

## 8. pptx-to-html skill（**已移除**，历史存档）

> **2026-08-31 更新**：pptx-to-html 已被后端提交 `12d1080` 移除（`skills/pptx-to-html/` 目录删除，hyperframes 的 `SkillConfig` 不再有 `depends_on`，注入清单 = `read-document` + `hyperframes`）。本节仅作历史存档，上游同步时**无动作**。

pptx-to-html 不是 HyperFrames skill，原为 hyperframes 的技能依赖（历史上 `oh-wrapper.sh` 的 `SKILL_DEPS` 与 backend `SkillConfig.depends_on` 均声明过，两者均已随各自重构消失）。原项目补丁（路径/脚本名/Phase 2 能力描述 + relationship 路径双重前缀修复）曾随迁移落地，要点存档：

- `SKILL.md`：脚本名 `convert_pptx_to_html_v2.py`、路径 `/root/.openharness/skills/pptx-to-html/`，无云环境残留。
- `scripts/pptx_path.py`（`normalize_pptx_path` 公共 helper）。
- Python 依赖（`python-pptx` / `Pillow` / `PyYAML`）曾在镜像 `/opt/venv`。

---

## 9. 与原项目（OpenHarness_HyperFrames）的差异映射

| 维度 | OpenHarness_HyperFrames（原文档） | 本项目（Design_Agent_Platform） |
| --- | --- | --- |
| skill 工作目录 | `hyperframes_github_skills/`（仓库根） | `skills/hyperframes/` |
| 上游快照 + 同步脚本 | `hyperframes_github_skills_latest/` + `sync_hyperframes_skills.sh` | 无（手动拉取，§2） |
| Qwen3 脚本目录 | `hyperframes_github_skills/Qwen3-{TTS,ASR}-Script/`（与 skill 同级；.dockerignore 排除 + 单独 COPY） | `skills/hyperframes/qwen3-{tts,asr}/`（hyperframes bundle 内一级子项，随 bundle 展开注入，无需 COPY/.dockerignore） |
| 克隆脚本容器内路径 | `/opt/qwen3-tts-script/qwen3_tts_clone.py`（Dockerfile.fix COPY） | `/root/.openharness/skills/qwen3-tts/qwen3_tts_clone.py`（put_archive 注入即得；旧 `/skills/...` 路径随分发重构失效） |
| 技能进容器 | Docker COPY → `/opt/oh-skills-builtin/` → wrapper 先删后拷 → `/root/.openharness/skills/` | 不 bake：compose 挂载 `./skills:/skills:ro` 给 **backend**（打包源）→ backend 打包（pool/skills.py，标准技能整目录 + bundle 展开一级子项）→ put_archive 注入容器 `/root/.openharness/skills/`（激活前分发，池容器不挂 /skills） |
| 镜像构建 | 主 Dockerfile + `Dockerfile.fix` 增量层，四段式 tag | 单多阶段 Dockerfile，`design-agent-platform:latest` |
| 技能热更新 | 需补丁层重建 | 改 `skills/` 即生效 |
| httpx 安装 | `Dockerfile.fix` 装进 venv | 已在 `/opt/venv`（Dockerfile builder） |
| bundled chrome 兜底 | Dockerfile + Dockerfile.fix 两处 ensure | Dockerfile 已有（§4） |
| pptx-to-html | `pptx2html_github_skills/`，需打 §8 补丁 | 已移除（提交 `12d1080`；§8 仅存档） |
| Qwen 环境变量入口 | compose `openharness`/`api` 服务直传（技能在同容器跑） | compose `backend` 服务 → backend 进程 → **池容器**（manager 前缀透传，§10.2 已落地） |
| 参考音频 | `assets/tts-ref`（仓库根）+ compose volume 挂 `/opt/tts-ref` | `skills/hyperframes/assets/tts-ref/`（bundle 内，展开注入后 `/root/.openharness/skills/assets/tts-ref/` 零配置直用）；仓库外音频机制已失效（池容器不挂 `/opt/tts-ref`，见 §3.7） |
| 会话执行位置 | api/openharness 容器内直接跑 oh | warm_pool 池容器内跑 oh（`SESSION_RUNTIME=warm_pool` 默认） |

---

## 10. 适配落地记录（2026-08-20，OpenSpec `adapt-hyperframes-qwen-patches` 已实施）

> 原"适配待办清单"已全部实施完毕；本节转为落地记录，供上游同步后照此核对。实施细节见 `openspec/changes/adapt-hyperframes-qwen-patches/`（proposal/design/specs/tasks）。

### 10.1 skill 文件（`skills/hyperframes/` 内，已落地）

| # | 文件 | 改动 | 状态 |
| --- | --- | --- | --- |
| 1 | `media-use/audio/scripts/lib/tts.mjs` | `QWENTTS_CLONE_SCRIPT_DEFAULT`：`/opt/qwen3-tts-script/qwen3_tts_clone.py` → `/skills/hyperframes/qwen3-tts/qwen3_tts_clone.py` | ✅ |
| 2 | `media-use/audio/references/tts.md` | 两处 `/opt/qwen3-tts-script/` 路径 → `/skills/hyperframes/qwen3-tts/`（含 "baked into the image" 措辞改 "mounted into every session container"） | ✅ |
| 3 | `qwen3-tts/README.md` | 快速开始的旧项目路径 `cd /root/projects/OpenHarness_HyperFrames/Qwen3-TTS-Script` → 容器内路径说明；H1 改 `# qwen3-tts — ...` | ✅ |
| 4 | `qwen3-asr/README.md` | 姊妹目录表述 `Qwen3-TTS-Script/` → `qwen3-tts/`；H1 改 `# qwen3-asr — ...`；`qwen3_asr_server.py` 头注释同步 | ✅ |
| 5 | `media-use/scripts/lib/qwenasr.mjs` | 头注释引用 `Qwen3-ASR-Script/README.md` → `qwen3-asr/README.md`、`docs/hyperframes-skill-openharness-patches.md` → `skills/docs/...` | ✅ |
| 6 | `media-use/audio/references/transcribe.md` | `Qwen3-ASR-Script/` 引用 → `skills/hyperframes/qwen3-asr/` | ✅ |

### 10.2 backend 透传（§5.3 待办，已落地）

| # | 文件 | 改动 | 状态 |
| --- | --- | --- | --- |
| 1 | `backend/app/pool/manager.py` | `_create_container` env_list 透传 `QWENTTS_*` / `QWENASR_*` 前缀（空值同样透传；参考音频走 `/skills` 推荐路径时无需额外 bind；音频在仓库外才需补 `/opt/tts-ref:ro` bind，宿主路径反查或 `.env` 绝对路径） | ✅ |
| 2 | `backend/app/runtime/container.py` | `_ENV_PASSTHROUGH_PREFIXES` 加 `"QWENASR_"` | ✅ |

> 另修既有配置缺口：`docker-compose.yml` backend 服务补 `SESSION_IMAGE=design-agent-backend:latest`（原默认 `design-agent-platform:latest` 无此镜像，预暖池容器创建会 404 失败）。

### 10.3 已完成记录（2026-08-20 本次会话）

- 本文档重写适配（含 §5 构建配置同步）。
- `.env.example` 加 Qwen 语音服务变量块。
- `docker-compose.yml` backend 服务加 `QWENTTS_*` / `QWENASR_*` 环境变量 + `/opt/tts-ref` 参考音频挂载。
- 参考音频目录收编为 `skills/hyperframes/assets/tts-ref/`：`assets/README.md` 链接/挂载说明改写为本项目版；`.gitignore` 排除音频内容（留 `.gitkeep`）；推荐 `QWENTTS_REF_AUDIO` 直接用 `/skills/hyperframes/assets/tts-ref/...` 零配置路径（`/opt/tts-ref` 挂载降级为仓库外音频的可选覆盖）。
- OpenSpec 变更 `adapt-hyperframes-qwen-patches` 实施落地：§10.1 skill 文件 6 项 + §10.2 backend 透传 2 项全部完成；容器内验证通过（§6：node --check 语法 OK、qwentts=33、qwenasr 命中 12 文件、路径残留 0、池容器 env 9 个 Qwen 变量可达、克隆脚本可见）；单句克隆冒烟（§6.2）待 QwenTTS 服务在线后补。任务 3.6 / 4.1 状态以 tasks.md 为准。

---

## 11. 变更历史

| 日期 | 来源 | 内容 |
| --- | --- | --- |
| 2026-06-23 | 原项目 `de72011` (v1.3) | 升级 HyperFrames skill 至 v0.7.2；QwenTTS 接入共享音频引擎 `tts.mjs`（最高优先级 provider） |
| 2026-06-25 | 原项目 | 接入 pptx-to-html skill（路径/脚本名/依赖适配 + relationship 双重前缀 bug 修复） |
| 2026-07-06 | 原项目 | build 时预装 pinned bundled chrome，根治首次运行 `browser ensure` 下载卡住 |
| 2026-07-08 | 原项目 | 同步 v0.7.42；上游 `hyperframes-media` → `media-use` 重命名，补丁按意图重映射 |
| 2026-07-27 | 原项目 (v1.4) | QwenTTS 改为克隆脚本调用（`qwen3_tts_clone.py` upload 模式，环境变量换血为 REF_AUDIO/REF_TEXT/CLONE_SCRIPT） |
| 2026-07-28 | 原项目 | 同步 v0.7.77；QwenTTS v1.4 补丁逐字重放；文档点重映射（SKILL.md/audio.md/setup-providers.md） |
| 2026-07-31 | 原项目 (v1.5) | 补丁三 QwenASR：共享客户端 + 三入口接入 + 7 处文档 + 4 个容器侧变量 |
| 2026-08-20 | 原项目 §16 | Qwen3 脚本目录收编进 skill 目录（原项目内 `hyperframes_github_skills/Qwen3-*-Script/`） |
| 2026-08-20 | **本项目** | 文档从 OpenHarness_HyperFrames 移植并全面适配：目录约定/构建链路/验证命令改写为本项目版（§1/§2/§5/§6）；Qwen3 目录映射为本项目 `skills/hyperframes/qwen3-{tts,asr}/`（§9）；`.env.example` + `docker-compose.yml` 补 Qwen 环境变量与参考音频挂载（§10.3）；skill 文件与 backend 透传待办列 §10.1/§10.2 |
| 2026-08-20 | **本项目** | 参考音频目录收编进技能目录 `skills/hyperframes/assets/tts-ref/`：推荐 `QWENTTS_REF_AUDIO` 用 `/skills/...` 零配置路径（`/opt/tts-ref` 挂载降级为仓库外音频的可选覆盖）；`assets/README.md` 改写为本项目版；`.gitignore` 排除音频内容；§2 上游同步排除名单加 `assets/` |
| 2026-08-20 | **本项目** | **实施剩余适配待办（OpenSpec `adapt-hyperframes-qwen-patches`）**：skill 文件 6 项路径修正（tts.mjs 克隆脚本默认路径 → `/skills/hyperframes/qwen3-tts/`、tts.md/qwen3-tts/README/qwen3-asr/README/qwenasr.mjs/transcribe.md 路径与措辞同步）；backend 透传 2 项（manager.py 池容器前缀透传、container.py 前缀补 `QWENASR_`）；另修 `SESSION_IMAGE` 配置缺口（compose 补 `design-agent-backend:latest`）；容器内验证通过（§10.3），单句克隆冒烟待 QwenTTS 服务在线后补 |
| 2026-08-31 | **本项目** | **文档随 backend 技能分发重构全面改写**（重构提交 `1fbe21a`/`3181e8a`：池容器不再挂 `/skills`，backend 从自身 `/skills` 整目录打包经 put_archive 注入容器 `/root/.openharness/skills/`；oh-wrapper.sh 与 process 运行时已删除）：§1 分发链路/目录树/目录角色表改写；**Qwen 资源容器内路径迁移**——克隆脚本与参考音频推荐路径 `/skills/hyperframes/...` → `/root/.openharness/skills/hyperframes/...`（§3.1/§3.3 注入点⑥/§3.6/§3.7/§5.2；skill 文件内旧值待 OpenSpec `sync-hyperframes-upstream-2026-08` 上游同步时随补丁重放迁移，见 §3.3/§3.6 迁移待办注记）；compose `/opt/tts-ref` 挂载与 `QWENTTS_REF_AUDIO_HOST_DIR` 对池容器失效（仓库外音频不可用，§3.7/§5.3）；§6.2 池容器验证命令改用注入路径；pptx-to-html 已移除（提交 `12d1080`，§8 转历史存档）；Qwen 环境变量透传链路未受重构影响（§5.3/§10.2 维持） |
| 2026-09-01 | **本项目** | **实施上游同步（OpenSpec `sync-hyperframes-upstream-2026-08`）**：工作版本从 0.7.77 基线同步至上游 0.8.20（116 处文件级差异：102 上游变更 + 14 含 qwen 文件）；新增 skill `hyperframes-audio/` 与根级 `python-encoding.test.mjs`、多个 `*.test.mjs`、hyperframes-core/registry 3 个 references 文档；跟随上游删除 `embedded-captions/references/test-set.md`、`themes/PORTING.md`；Qwen 补丁全部重放（代码 4 文件 + qwenasr.mjs + 文档 7 处；上游 tts.mjs 仅 ffprobe `"--"` 一处本体变化已保留，`transcribe.mjs` 上游重构 `let→const engine` 已以上游为底重注入补丁，`media-use/SKILL.md` 上游精简 description 后按意图最小插入 Qwen 提示）；**路径迁移落地**——`tts.mjs` `QWENTTS_CLONE_SCRIPT_DEFAULT` 与 `tts.md`/`.env.example` 推荐路径全部改为 `/root/.openharness/skills/hyperframes/...`；§3.3/§3.6 迁移待办注记已完成使命；技能说明文档重写为本项目版（backend 打包注入链路 + skill 清单含 hyperframes-audio），现位于 `skills/docs/README-hyperframes_v0.8.20.md`（原 `skills/hyperframes/README.md` 在上游同步的「先删后拷」中随上游无此文件而丢失，已迁出技能目录）；验证结果见 tasks.md 任务组 5 |
| 2026-09-01 | **本项目** | **bundle 展开路径再迁移（OpenSpec `sync-hyperframes-upstream-2026-08` 任务组 6，适配后端提交 `93d3519`）**：后端修复"hyperframes Skill not found"——hyperframes 是技能 bundle（顶层无 SKILL.md，入口在 `hyperframes/hyperframes/`），整目录注入后 SKILL.md 落二级目录而 oh 只扫描一级，故打包时展开一级子项（含无 SKILL.md 的 `qwen3-tts/` / `qwen3-asr/` / `assets/`，见 `backend/docs/SKILL_BUNDLE_INJECTION.md`）。**Qwen 资源容器内路径随之去 hyperframes 层**：克隆脚本 `/root/.openharness/skills/qwen3-tts/qwen3_tts_clone.py`、参考音频 `/root/.openharness/skills/assets/tts-ref/...`（tts.mjs 注入点⑥、tts.md、`.env.example`、README、本档 §1/§3.7/§5/§6.2/§9 同步）；`tts.mjs` 引用 qwenasr.mjs 的相对路径与 bundle 内 `../` 跨技能引用不受影响；qwentts/qwenasr 判据不变 |
| 2026-09-07 | **本项目** | **统一 hyperframes 为「引擎 npm 0.8.20 + 技能 skills/ 0.8.20」（OpenSpec `unify-hyperframes-cli-0-8-20`）**：技能集合版本确证为 **0.8.20**（提交 `92067a0`/`59c8aec`，与 npm `hyperframes@0.8.20` 发布于 2026-08-30 同源），本文档与项目记录中的「0.8.x」统一更正为 0.8.20。**分层澄清**——**引擎/CLI**（npm 包 `/usr/local/lib/node_modules/hyperframes`，含自带 `dist/skills/{hyperframes,hyperframes-cli}` 与 onnx 原生模块）与**技能集合**（`skills/hyperframes/`，Qwen 适配在**技能层**：`media-use/audio/scripts/lib/tts.mjs` + `qwen3-tts/qwen3_tts_clone.py` + `qwen3-asr/`）是两层，`skills/` 内**不含引擎代码**（顶层无 package.json/dist/cli.js）。Dockerfile 变更：Node 20 → **22**（NodeSource 源；0.8.20 依赖 `puppeteer-core@25.10.0` 要求 `node >= 22.12.0`，严格于包自身 `engines: node>=22`）、`hyperframes@0.6.102` → **`@0.8.20`**、新增 `ln -sf /usr/local/lib/node_modules/hyperframes/dist/cli.js /usr/local/bin/hyperframes`（修复 bin 软链缺失导致 `npx hyperframes` 绕过本地引擎联网下载 latest）、新增 `ENV HYPERFRAMES_SKIP_SKILLS=1`（`--skip-skills` 标志在 0.8.20 仍被官方标注为 `[temporarily ignored]`）；compose backend 增该变量以透传池容器。阶段 0 容器内实测：node v22.23.2 下 `--version`=0.8.20、`init --non-interactive --example=blank` 成功、`onnxruntime-node` 加载 OK、CLI 内 `openharness` 关键字 **0 次**（其 `skills` 命令不写 oh 技能目录，不覆盖 Qwen 适配技能）。**镜像需重建才生效**（运行镜像为 2026-08-21 旧构建） |
| 2026-09-09 | **本项目** | **内网（无外网）离线适配**：迁移到内网服务器后实测两个失败——① `npx hyperframes@latest init` 强制去 registry 下载（60s 超时）；② `hyperframes init --name … --aspect 16:9` 报 `Unknown flag: --aspect`（0.8.20 的 `init` 项目名是**位置参数**，画面比例用 `--resolution`，**不存在** `--name` / `--aspect`）。根因：`@latest` 写法来自上游技能 `hyperframes/SKILL.md`「Keep the project's CLI current」的版本升级探针（模型把它泛化到 `init`）；30s 超时另叠加 telemetry 联网与 `init` 的 GitHub 技能刷新。处置三层——**提示词层**：`backend/app/plugins/hyperframes/prompts.py` 增「HyperFrames 命令约定（离线容器）」4 条（禁用 `@latest` 等显式版本说明符；`init` 用位置参数 + `--resolution`；跳过 `skills update` / `upgrade`；命令超时先怀疑联网而非重试）；**技能层**：`hyperframes/SKILL.md` 与 `hyperframes-cli/references/upgrade-info-misc.md` 去掉 `npx hyperframes@latest`，改为本地 `hyperframes` 并加「离线/锁定版本直接跳过」说明（**上游同步会覆盖，须重放**）；**镜像/环境层**：runtime ENV 新增 `HYPERFRAMES_NO_TELEMETRY=1` 与 `DO_NOT_TRACK=1`（依据 `media-use/scripts/lib/telemetry.mjs` 的 `optedOut()`——CLI 与 media-use 共用 `HYPERFRAMES_NO_TELEMETRY` / `DO_NOT_TRACK` / CI / dev 四种 opt-out），并 `npm config set fetch-retries 0` + `fetch-timeout 5000` + `fetch-retry-maxtimeout 5000` 让离线拉取快速失败，避免耗尽 oh 的 30~60s 命令超时（builder 阶段仍需正常重试，故只在 runtime 关闭）；compose backend 增 `HYPERFRAMES_NO_TELEMETRY=1` 透传 |

---

## 附：QwenASR 补丁详录（补丁三，v1.5）

> 从原项目 §15 移植，注入点内容不变（仅路径前缀 `hyperframes_github_skills/` → `skills/hyperframes/`）。当前 skill 文件已含全部注入点（验证命中 12 文件），此节作为上游同步时的重放依据。

### A.1 意图与架构

把部署在**远端 GPU 机**的 QwenASR wrapper 服务集成为转写链路**最高优先级**引擎（仿 QwenTTS 模式）：一次 HTTP POST 同时拿回文本 + 词级时间戳（ForcedAligner 强制对齐，秒、全局时间轴），替代容器内 CPU 跑 whisper.cpp/whisperx 的慢速路径。

- **服务端**（非本仓交付边界，仅参考脚本入库）：`skills/hyperframes/qwen3-asr/qwen3_asr_server.py` — FastAPI wrapper + `Qwen3ASRModel.LLM`（vLLM **offline** backend，**非** OpenAI-compatible `vllm serve`）+ ForcedAligner。默认模型：ASR=`Qwen/Qwen3-ASR-1.7B`（转写+LID），对齐=`Qwen/Qwen3-ForcedAligner-0.6B`。部署/服务端变量（`QWEN3_ASR_*`）见 `skills/hyperframes/qwen3-asr/README.md`，**不进镜像不进 compose**。
- **skills 侧**：仅 HTTP 客户端接入，零新依赖（Node 18+ 原生 fetch/FormData）。
- **API 契约**：`POST /transcribe` multipart（file/language/model/timestamps）→ `{ok,language,text,words:[{text,start,end}],duration_s}`；超长 413；静音 `{ok:true,text:"",words:[]}`；`GET /healthz`。

### A.2 容器侧环境变量（4 个，全部经 `.env` → compose → backend 透传）

| 变量 | 说明 |
| --- | --- |
| `QWENASR_URL` | 设置即启用 qwenasr 引擎（最高优先级）；未设时行为与上游完全一致 |
| `QWENASR_MODEL` | 可选，设置才随请求透传 `model` 字段（默认服务端决定） |
| `QWENASR_TRANSCRIBE_PATH` | 可选，转写接口路径，默认 `/transcribe` |
| `QWENASR_TIMEOUT_MS` | 可选，请求超时，默认 600000（与服务端 `QWEN3_ASR_MAX_AUDIO_SEC` 413 构成长音频双层防护） |

### A.3 注入点（全部，上游同步后照此重放）

**① 共享客户端（新增文件）**：`media-use/scripts/lib/qwenasr.mjs`（~94 行 ESM）— 导出 `qwenAsrConfigured()` / `transcribeViaQwenASR(audioPath,{lang})`；ISO→Qwen 语言全名映射（仅 aligner 11 语言 zh/en/yue/fr/de/it/ja/ko/pt/ru/es，表外语言不发 `language` 字段交服务端 LID）；任何运行期失败（不可达/非 200 含 413/`ok:false`/超时/JSON 解析失败）返回 `null`。上游同步时整文件直接拷回。

**② 入口 A**：`media-use/scripts/transcribe.mjs` — import qwenasr.mjs；引擎链 `qwenasr（$QWENASR_URL 设置时最高优先级）→ parakeet → whisper.cpp`；`--engine qwenasr|parakeet|whisper` 可强制；`runQwenASR()` 成功写 `{text,language,words}` 并 `report("qwenasr",…)`；引擎选择尾部必须是 `else if (engine === "whisper")`（裸 else 会在 qwenasr 成功后误跑 whisper 覆盖结果）。

**③ 入口 B**：`media-use/audio/scripts/lib/tts.mjs#transcribeWav()` — 函数开头注入 QwenASR 分支（import `isAbsolute` + qwenasr.mjs，相对路径 `../../../scripts/lib/qwenasr.mjs`）：成功且 words 可用时映射为既有 flat 词数组 `[{id,text,start,end}]` 直接返回（不再 spawn `npx hyperframes transcribe`）；失败落回 whisper.cpp 原路径。**不触碰**同文件 QwenTTS 补丁（§3）的任何注入点。

**④ 入口 C**：`embedded-captions/scripts/transcribe.cjs` — 内联 ~40 行 CJS 孪生客户端（顶注 "CJS twin of media-use/scripts/lib/qwenasr.mjs (keep the two in sync)"，embedded-captions 独立分发不跨 skill import）；引擎链 `qwenasr → whisperx → whisper.cpp`，`TRANSCRIBE_ENGINE=qwenasr|whisperx|whisper` 可强制；main 改 async（`main()` 包装 `_main()`，尾部 `main().catch(…exit(1))`）；成功时 words 补 `type:"word"`、`engine="qwenasr"`；既有静音守卫/尾部幻觉裁剪保持不动。

**⑤ 文档补丁（7 处）**：`media-use/SKILL.md`（frontmatter description）、`media-use/references/audio.md`、`media-use/references/setup-providers.md`、`media-use/references/operations.md`、`media-use/audio/references/transcribe.md`（新增 `## QwenASR (remote deployment)` 节：架构/4 变量表/入口/fallback 语义）、`embedded-captions/SKILL.md`（引擎链）、`talking-head-recut/SKILL.md`（callout + `jq '.words'` 转换）。

### A.4 fallback 语义（三入口一致）

- **结果可用 ⇔** `ok:true` 且 `words` 为非空数组（或静音 `[]` 且 text 为空）；否则**整体丢弃完整回退**，禁止 QwenASR 文本与其他引擎时间戳混合。判定实现：`Array.isArray(words) && (words.length > 0 || text.trim() === "")`。
- **auto 模式**（仅设 `QWENASR_URL`）：运行期失败 `console.error` 一行后优雅回退既有本地链。
- **显式指定**（`--engine qwenasr` / `TRANSCRIBE_ENGINE=qwenasr`）：失败 fail-fast 非零退出（入口 A exit 1，入口 C exit 4）；未配 URL 同样 fail-fast 并报错指明 `$QWENASR_URL`。
- **URL 未设**：三入口行为与上游完全一致，日志无 qwenasr 痕迹。

### A.5 上游同步重放说明

1. 重放判据：`grep -ril qwenasr skills/hyperframes/` 应命中 **12 个文件**（7 文档 + 3 补丁脚本 + 共享客户端 + `qwen3-asr/README.md`）；覆盖上游新版后命中数不足即为丢补丁。
2. ① 客户端为新增文件直接拷回；②③④ 按 A.3 意图在对应函数重新注入（上游结构变化时按意图适配）；④ 的内联客户端需与①保持同步。
3. 服务端参考脚本 `skills/hyperframes/qwen3-asr/` 不随上游同步覆盖（OpenHarness 自有目录）。
4. 验证按 §6（容器内执行）。
