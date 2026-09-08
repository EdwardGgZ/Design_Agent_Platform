# SVG Icon Library（本地离线图标库）

容器内路径：**`/root/.openharness/skills/icons/`**（所有会话类型均注入）。

提供 **6732 个 SVG 图标**，分属三个库。**全部本地文件**：无网络请求、无图标字体、无 CDN，满足「禁止下载安装 / 禁止 CDN / 禁止 Google Fonts」的渲染约束。

## 1. 三个库

| 库 | 风格 | 数量 | viewBox | 着色属性 |
|---|---|---|---|---|
| `chunk` | fill · 直线几何（直角、硬朗） | 640 | `0 0 16 16` | `fill` |
| `tabler-filled` | fill · 贝塞尔曲线（圆润、有机） | 1053 | `0 0 24 24` | `fill` |
| `tabler-outline` | **stroke** · 线性描边（轻量、精致） | 5039 | `0 0 24 24` | `stroke`（源文件已带 `fill="none"` `stroke-width="2"`） |

> `chunk` 与 `tabler-filled` 都是填充，真正区别是**直线 vs 曲线**几何；`tabler-outline` 是唯一的描边库。

## 2. 用法（HyperFrames 场景 = HTML + headless Chrome）

源文件统一用 `currentColor`：

```xml
<!-- chunk/home.svg -->
<svg width="24" height="24" viewBox="0 0 16 16" fill="currentColor" ...>
  <path d="..." fill="currentColor"/>
</svg>
```

### 2.1 推荐：内联 SVG（可着色、可动画）

把文件**读进来**，把 `<svg>…</svg>` 原样贴进场景 HTML：

```bash
cat /root/.openharness/skills/icons/tabler-outline/home.svg
```

```html
<!-- fill 类库（chunk / tabler-filled）：改 fill -->
<svg viewBox="0 0 24 24" fill="#0076A8" width="48" height="48" xmlns="http://www.w3.org/2000/svg">
  <path d="……（来自源文件）"/>
</svg>

<!-- stroke 类库（tabler-outline）：必须保留 fill="none"，改 stroke -->
<svg viewBox="0 0 24 24" width="48" height="48" fill="none" stroke="#0076A8"
     stroke-width="2" stroke-linecap="round" stroke-linejoin="round" xmlns="http://www.w3.org/2000/svg">
  <path d="……（来自源文件）"/>
</svg>
```

要点：
- 删掉源文件的 `width`/`height`，用外层属性或 CSS 控制尺寸（推荐 **32–48px**，再小辨识度差）；
- **必须保留 `viewBox`**，否则图形会错位/裁切；
- 也可以保留 `currentColor`，改为给父元素设 `color: #0076A8` —— 仅内联时有效；
- 内联后可对内部元素做动画（描边生长、指针旋转、脉冲等，见 `hyperframes-animation` 的 `svg-path-draw` / `svg-icon-enrichment` 规则）。

### 2.2 备选：`<img>` 引用（不可着色、不可动画）

先把图标复制到工程资源目录，再按相对路径引用（hyperframes 工程约定 `src="assets/…"`）：

```bash
mkdir -p assets/icons
cp /root/.openharness/skills/icons/tabler-outline/home.svg assets/icons/
```

```html
<img src="assets/icons/home.svg" width="48" height="48" />
```

> ⚠️ `<img>` 引入的 SVG 是独立文档，**不继承外部 `color`**，`currentColor` 会退化为黑色。
> 用这种方式时，必须先用 `sed` 把源文件里的 `currentColor` 替换为固定色值，
> 或只在对颜色无要求（纯黑图标）时使用。**需要指定颜色时改用 2.1 内联。**

## 3. 找图标

`chunk` / `tabler-filled` 只有文件名；`tabler-outline` 每个文件头带 `tags:` / `category:` 注释（5039/5039 全覆盖），可做语义搜索：

```bash
ICONS=/root/.openharness/skills/icons

# 文件名匹配（三个库通用）
ls $ICONS/chunk          | grep home
ls $ICONS/tabler-filled  | grep home
ls $ICONS/tabler-outline | grep chart

# 语义匹配（仅 tabler-outline，按注释里的 tags / category 搜）
grep -rl "tags:.*home"      $ICONS/tabler-outline | head
grep -rl "category: Math"   $ICONS/tabler-outline | head
```

先 `ls | grep` 粗筛，再 `cat` 确认造型：`grep` 命中多时，逐个 `cat` 看路径数据是否够简洁（路径过于复杂的图标在小尺寸下会糊成一团）。

## 4. 风格规则

**没有默认库 —— 按内容调性主动选。** 先看素材基调，再锁定一个库：

- **`chunk`** —— 填充，仅由直线命令（M/L/H/V/Z）构成；棱角锐利、结构感强、小尺寸辨识度高。
- **`tabler-filled`** —— 填充，由贝塞尔曲线和弧线（C/A）构成；圆润柔和，更暖。
- **`tabler-outline`** —— 描边（线稿）；通透精致。

| 内容调性 | 推荐库 |
|---|---|
| 科技 / 工程 / 企业 / 数据 | `chunk` |
| 生活 / 健康 / 家居 / 养生 | `tabler-filled` |
| 轻量、精致、极简展示（仅屏幕观看） | `tabler-outline` |

> 上表是参考而非硬规则。调性不匹配任何一行时，选视觉气质最贴合的库，并说明选择理由。

**一次产出 = 一个库。** 开头选定后全程只用该库；某个图标缺失时，在**同一库内**找最接近的替代，**绝不跨库拼补**。

⚠️ 同一份产出中**禁止混用不同库的图标**。

## 5. 渲染前自检

- [ ] 每个图标位置都有**可见图形**（不是空白、不是方块/问号、不是 `<img>` 裂图）；
- [ ] 没有用 **emoji / Unicode 符号 / 外链图标**代替本库；
- [ ] `viewBox` 保留、`width`/`height` 按布局显式指定；
- [ ] `tabler-outline` 保留 `fill="none"` 且颜色写在 `stroke` 上；
- [ ] 用 `<img>` 时已把 `currentColor` 换成固定色值（否则渲染为黑）；
- [ ] 整份产出只用了**一个库**。
