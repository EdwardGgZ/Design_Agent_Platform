<!-- 最后更新：2026-09-07（同步上游 0.8.20，OpenSpec sync-hyperframes-upstream-2026-08；版本表述由 0.8.x 更正为 0.8.20） -->

# hyperframes — HyperFrames Skill 集合（Design_Agent_Platform 工作版本）

HyperFrames Agent Skills 集合的**工作版本**：上游 `heygen-com/hyperframes` 的 skill 集合 + 本项目 QwenTTS/QwenASR 定制补丁。每个子目录是一个独立 skill，入口为其中的 `SKILL.md`（frontmatter 含 `name` / `description`，agent 据此路由）。

本目录随仓库版本化。上游对照快照在 `skills/hyperframes_github_skills_latest/`（gitignore 忽略，手动拉取）。

## 分发链路（backend 打包注入，容器不挂 /skills）

```
宿主机 ./skills ──compose 只读挂载──▶ backend 容器 /skills（打包源）
                                        │
     backend pool/skills.py 按 resolve_skill_names 打包
     （标准技能整目录；bundle 展开一级子项，见 backend/docs/SKILL_BUNDLE_INJECTION.md）
                                        │  （aiodocker put_archive，会话释放时清空）
                                        ▼
     池/会话容器 /root/.openharness/skills/（oh 实际加载点，只扫描一级 <skill>/SKILL.md）
```

- **热更新**：改本目录文件即生效（backend 下次打包注入取新内容），无需重建镜像。
- **bundle 展开注入**：本目录是技能 bundle（顶层无 `SKILL.md`），backend 打包时展开一级子项——容器内本目录下的一级子项 `X/` 直接位于 `/root/.openharness/skills/X/`（如 QwenTTS 克隆脚本 `/root/.openharness/skills/qwen3-tts/qwen3_tts_clone.py`、参考音频 `/root/.openharness/skills/assets/tts-ref/`）；bundle 内 `../兄弟技能/` 相对引用在展开后依然成立。

## Skill 清单

### OpenHarness 自有（上游同步不覆盖）

| 目录 | 说明 |
| --- | --- |
| `qwen3-tts/` | QwenTTS 声音克隆脚本（`qwen3_tts_clone.py`），随 hyperframes 整目录打包注入；部署参考见其 README |
| `qwen3-asr/` | QwenASR 服务端参考脚本（部署在远端 GPU 机，不参与容器运行） |
| `assets/` | 运行时资源（`tts-ref/` QwenTTS 参考音频，音频内容 gitignore 排除、按需自备；放此处即随打包进入会话容器） |

### 视频 / 媒体

| Skill | 说明 |
| --- | --- |
| `hyperframes` | 总路由入口：不确定用哪个 skill 时从这里进 |
| `general-video` | 通用视频生成 |
| `faceless-explainer` | 解说视频（脚本→分镜→合成） |
| `product-launch-video` | 产品发布视频 |
| `pr-to-video` | PR 稿→视频 |
| `music-to-video` | 音乐卡点视频 |
| `talking-head-recut` | 数字人口播剪辑 |
| `embedded-captions` | 内嵌字幕（含转写引擎链） |
| `hyperframes-audio` | 已放置音频的混音（fade/crossfade/ducking/fx-chain，上游 0.8.20 新增） |

### 媒体基建

| Skill | 说明 |
| --- | --- |
| `media-use` | Agent Media OS：BGM/SFX/图片/图标/语音/TTS 共享引擎（**含 QwenTTS/QwenASR 补丁**） |
| `hyperframes-animation` | 动画模式库 |
| `hyperframes-keyframes` | 关键帧编排 |
| `motion-graphics` | 动效图形 |

### 核心与工具

| Skill | 说明 |
| --- | --- |
| `hyperframes-core` | 合成语言核心（剪辑/时间轴/音频放置） |
| `hyperframes-creative` | 创意风格库 |
| `hyperframes-registry` | 组件注册表 |
| `hyperframes-cli` | CLI 用法参考 |
| `figma` | Figma 导入 |
| `slideshow` | 幻灯片 |
| `remotion-to-hyperframes` | Remotion 工程迁移 |

## 上游同步与补丁

同步流程、QwenTTS/QwenASR 补丁的注入点详录与重放判据，见 **`skills/docs/hyperframes-skill-openharness-patches.md`**（唯一权威指南）。要点：

1. 先删后拷覆盖（排除 `qwen3-tts/` / `qwen3-asr/` / `assets/`，README 随删后重写）；
2. 按补丁文档 §3 / 附录 A 重放补丁（判据：`grep -ril qwenasr` 命中 12 文件、`tts.mjs` qwentts ≥ 33）；
3. 全部验证在既有容器内执行（docker exec），无需重建镜像。
