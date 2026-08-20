<!-- 最后更新：2026-08-20 -->

# assets — 运行时资源

hyperframes 技能目录内的运行时资源（区别于构建期资源 `docker/`）。随 `/skills`
只读挂载自动进所有会话容器，**无需额外挂载配置**。

## tts-ref/ — QwenTTS 参考音频

QwenTTS 声音克隆的参考音频存放目录。**推荐用法（零配置）**：

- 音频文件放本目录（wav/mp3/flac/ogg，时长 1~30 秒，服务端硬校验）；
- `.env` 中 `QWENTTS_REF_AUDIO` 填**容器内 `/skills` 路径**，
  如 `/skills/hyperframes/assets/tts-ref/reference.wav`；
- 配套转写文本 `QWENTTS_REF_TEXT`（ICL 克隆必填）；
- `/skills` 已挂载进 backend 与池容器，上述路径开箱即用，无需任何 bind。

**替代用法（音频放仓库外）**：`.env` 设 `QWENTTS_REF_AUDIO_HOST_DIR` 指向宿主机
目录，compose 会挂载到容器 `/opt/tts-ref`（ro），此时 `QWENTTS_REF_AUDIO` 填
`/opt/tts-ref/...` 路径。

目录内容不入 git（`.gitignore` 已排除，按需自备参考音频）。

详见仓库根 [.env.example](../../../.env.example) 的 QwenTTS 分组、
[qwen3-tts/README.md](../qwen3-tts/README.md) 与
[补丁同步指南](../../docs/hyperframes-skill-openharness-patches.md)。
