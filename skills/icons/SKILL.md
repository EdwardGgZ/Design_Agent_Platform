---
name: icons
description: >
  Local offline SVG icon library — 6732 icons across three sets (chunk 640,
  tabler-filled 1053, tabler-outline 5039), all `currentColor`-based so they can
  be recolored and animated. Use when a scene, slide, or page needs an icon and
  no icon font / CDN / remote asset is allowed. Read `README.md` in this
  directory before picking icons: it defines the per-library usage
  (`fill` vs `stroke`), the search commands, and the "one library per output"
  rule. Do NOT substitute emoji or Unicode glyphs for icons.
---

# Icons — 本地 SVG 图标库

容器内路径：`/root/.openharness/skills/icons/`（所有会话类型均注入）。

```
icons/
├── README.md          ← 选图标前必读（用法 / 搜索 / 风格规则）
├── chunk/             (640)   fill · 直线几何 · viewBox 0 0 16 16
├── tabler-filled/     (1053)  fill · 贝塞尔曲线  · viewBox 0 0 24 24
└── tabler-outline/    (5039)  stroke · 线性描边   · viewBox 0 0 24 24
```

**离线自足**：全是本地文件，无网络请求、无图标字体、无 CDN —— 符合
「禁止下载安装 / 禁止 CDN / 禁止 Google Fonts」的渲染约束。

**何时使用**：需要在画面里放置图标（功能点、流程节点、数据指标、CTA 装饰等）时。
**何时不使用**：需要照片类素材（走 `media-use`）、品牌 logo（需用户提供或 figma 技能）。

完整用法、搜索命令与风格规则见 [README.md](README.md)。
