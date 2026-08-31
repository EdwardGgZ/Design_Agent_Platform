# 前端企业级 UI 改造总体方案

> 状态：**方案阶段（未实施）**。本文件是本次改造的**唯一总体依据**，后续各阶段 OpenSpec change 必须与之对齐；如实施中需要偏离，先更新本文件再改 change。
> 适用范围：`frontend/`（React 18 + TS + Vite 6 + Tailwind 4 + zustand + lucide）。
> 所有构建/测试须在既有 Docker 镜像内执行（禁止宿主机裸跑、禁止为测试重建基础镜像）。

---

## 1. 目标与非目标

### 1.1 目标（可验收）

| 编号 | 目标 | 验收口径 |
|---|---|---|
| G1 | 建立统一设计令牌与样式分层，消除"多代覆盖 + 死代码" | `demo.css` 拆分为 4 个分层文件；`drawio-layout`/`video-layout` 死规则清零；无同选择器重复定义 |
| G2 | 建立零依赖组件原语层，页面不再散装 CSS 类 | `src/components/ui/` 提供 12 个原语；模型/策略下拉、全部按钮、加载态、空态经原语实现 |
| G3 | 页面观感从"demo 原型"升级为"企业级控制台" | 卡片不再使用大面积高饱和渐变；顶栏有完整信息层级；加载为骨架屏、空态有插图 |
| G4 | 键盘/读屏可达性达标 | 全局 `:focus-visible`；下拉 Esc + 外点关闭 + 方向键；主页卡片可键盘进入；`prefers-reduced-motion` 生效 |
| G5 | 支持暗色主题与密度切换 | `[data-theme="dark"]` 令牌完整；密度切换作用于 `--space-*` 与控件高度 |
| G6 | 视觉回归可控 | 每阶段 1440/768 两档截图对比；`npm run build` + `npm run lint` 全绿 |

### 1.2 非目标

- 不改变路由结构与 `/design_agent/` basename（`router.tsx:44`），不调整页面 URL 语义。
- 不改变任何后端 API 契约（主页"使用概览"**只读复用**既有 `GET /v1/stats/overview`）。
- 不重构状态管理（zustand store 结构保持）、不动会话/WS 业务逻辑。
- 不引入第三方 UI 库（antd / MUI / Radix 一律不引）。
- 不做响应式至手机端的深度适配（保持现有 3 档断点，仅修复溢出与错位）。

---

## 2. 现状审计（证据清单）

### 2.1 技术栈与依赖

`frontend/package.json`：`react@18.3`、`vite@6.1`、`tailwindcss@4.0`（`@tailwindcss/vite` CSS-first）、`zustand@5`、`lucide-react@0.474`、`@tanstack/react-virtual`、`react-markdown`+`remark-gfm`、`ky`。**无任何 UI 组件库**。

### 2.2 样式体系：Tailwind 仅约 10%，1915 行全局 CSS 多代叠加

| 问题 | 证据 |
|---|---|
| 同选择器重复定义、末尾覆盖 | `.chat-messages` 422 / 1779 / 1911；`.panel-history` 228 / 1573；`.btn-new-session` 254 / 1584；`.msg-system` 431 / 1839；`.history-item` 278 / 1621；`.btn-video-action` 982 / 1744；`.btn-preview-toggle` 404 / 1715 |
| 整段"追加覆盖" | `demo.css:1567-1570` 注释自述"追加于文件末尾以覆盖上方同特异性规则" |
| **死代码** | `.page-detail.drawio-layout*`（208-225、1199、1216-1217、1233-1241）与 `.page-detail.video-layout*`（1182-1185）在 TSX 中**从未挂载**；实际只挂 `page-detail visible view-fade-in preview-open`（`ModuleWorkspacePage.tsx:486`）→ 40+ 条规则失效，且所有 `:not(.drawio-layout)` 恒真 |
| 双轨混写 | 全局类 + Tailwind 原子类 + 内联 `color-mix` 混用：`ModuleWorkspacePage.tsx:49`、`SpacePage.tsx:171/328`、`ArtifactPreview.tsx:147/160-164` |
| 硬编码色值 | `InputBar.tsx:185` 用 `var(--error, #dc2626)`（**令牌名不存在**，项目为 `--app-error`）；`demo.css:1890` `#0f172a`、`841` `#cdd6f4`、`847-853` Catppuccin 系列、多处 `rgba(0,0,0,x)` |

### 2.3 令牌与规范缺口

- 已有：颜色令牌 `--app-*`（`index.css:9-22`）+ `@theme inline` 映射（24-37）；间距 `--space-*`、`--leading-*`、`--radius-*`、`--shadow-*`、布局 `--header-height`/`--z-*`/`--container-page`（`demo.css:17-50`）。
- 缺口：**无字体层级 type scale**、无 `--ring` 焦点环令牌、阴影仅 3 档且无语义分级、无中性色阶（gray-50…900）。
- `html { font-size: 14px }`（`demo.css:51`）导致 rem 语义失真 —— **已识别为独立技术债**，本轮不强行纠正（见 §3.6 决策 D2）。
- 无全局 `:focus-visible`（仅 `:focus-within`）→ 键盘 Tab 无可见焦点。
- 无 `prefers-reduced-motion`（`history-pulse`、`videoPulse`、`avatar-breathe`、`blink-cursor` 常驻动画）。
- `tailwind.config.ts:7` 声明 `darkMode: ['selector','[data-theme="dark"]']`，但全仓无暗色令牌 → **暗色为空壳**。

### 2.4 页面级问题

| 区域 | 证据 | 问题 |
|---|---|---|
| 顶栏 | `AppHeader.tsx:22-48` | `justify-content:space-between` 但只有左侧内容 → 右半全空；无环境/版本标识、无用户区、无帮助入口 |
| 主页 | `demo.css:99-201`、`HomePage.tsx` | `padding:0 10%`（未用已有的 `--container-page`）；固定 2×2 + `max-height:68vh`；`.module-card-icon` 44px padding 大色块占卡片约 40%，`#16a34a`/`#d97706` 高饱和 + 白字；无"继续上次"、无数据概览 |
| 会话侧栏 | `SessionHistory.tsx` | 264px；无搜索、无时间分组、只有"关闭"无重命名/删除；loading/empty 仅文字（`history-empty`） |
| 工作区头部 | `ModuleWorkspacePage.tsx:495-519` | 仅标题 + 2 按钮；缺模型/执行策略/轮次/连接态等元信息 |
| 输入栏工具 | `demo.css:532-608` | 模型/策略下拉为 **CSS `display` 切换的绝对定位菜单**，无 Esc、无外点关闭、无方向键导航，`z-index: var(--z-dropdown)=50` < modal 200 |
| 消息流 | `MessageBubble.tsx:125-145`、`index.css:80-114` | 助手消息无时间戳/复制；markdown 代码块无语言标签与复制按钮 |
| 预览面板 | `ArtifactPreview.tsx:104-184` | 头部仅"下载/收起"；多轮切换用 `.btn-video-action` + 内联 `color-mix` 表达选中态；无"预览/源码/文件"分区 |
| 个人空间 | `SpacePage.tsx:100-150/209-243/259-297` | 缩略图为 CSS 渐变 + 图标（非真实内容）；loading 用 `space-empty` 文字行；分页平铺全部页码；无搜索/排序 |
| 空态与加载态 | 全站 | 一律"小图标 + 一行文字"，无骨架屏、无空态插图 |

### 2.5 可访问性与交互缺陷

- **真实 bug**：`HomePage.tsx:20` 卡片 `role="button" tabIndex={0}` 但**无 `onKeyDown`** → 键盘用户无法进入模块。
- 会话列表 `div + role="button"`（`SessionHistory.tsx:102-110`），缺 list/listitem 或 listbox/option 语义。
- Tab 焦点不可见（无 `:focus-visible`）。
- 下拉菜单无键盘操作与 `aria-expanded` 状态回传。

### 2.6 已具备的良好基础（**必须保留，不得破坏**）

- `ModalShell.tsx` / `DrawerShell.tsx` / `ConfirmDialog.tsx` 已用 `useFocusTrap`，支持 Esc 与 aria-modal（原语层复用同一 hook）。
- `Toaster.tsx` 已有 `role=status` + `aria-live` 分级（error 用 assertive）。
- 对话区已实现**居中 860px 阅读列 + 悬浮输入卡**（`demo.css:1760-1914`），是本次改造中最好的一版设计，保留并微调。
- 令牌体系已有雏形（`--app-*` + `@theme inline`），改造为扩展而非推翻。
- `MessageList` 已用虚拟滚动；`registry.tsx` 单一能力域清单驱动（新增模块零路由改动）。

---

## 3. 设计语言（目标规范）

### 3.1 原则

1. **中性为底、克制用色**：界面 90% 为中性灰阶，色彩只承担"状态"与"能力域标识"。
2. **层级靠层次而非色块**：用背景层级（page / surface / raised）、边框、阴影区分层级，不用大面积渐变。
3. **一致的控件契约**：同 variant + 同 size ⇒ 完全相同的高度、圆角、内边距、字号。
4. **状态完备**：每个可交互元素必须定义 hover / active / focus-visible / disabled / loading。
5. **可访问性内建**：语义标签 + aria + 键盘可达，不是事后补齐。

### 3.2 色彩系统（目标值）

中性色阶（**新增**，用于边框/文字/背景层次）：

| 令牌 | 值 | 用途 |
|---|---|---|
| `--gray-25` | `#fcfcfd` | 极浅底 |
| `--gray-50` | `#f9fafb` | 页面底 / hover |
| `--gray-100` | `#f2f4f7` | raised 底 |
| `--gray-200` | `#e4e7ec` | 默认边框 `--app-border` |
| `--gray-300` | `#d0d5dd` | 强边框 / 禁用边框 |
| `--gray-400` | `#98a2b3` | 占位符 / 三级文字 |
| `--gray-500` | `#667085` | 二级文字 `--app-text-muted` |
| `--gray-600` | `#475467` | 辅助文字 |
| `--gray-700` | `#344054` | 正文强调 |
| `--gray-800` | `#1d2939` | 一级文字 `--app-text` |
| `--gray-900` | `#101828` | 标题 |

品牌与语义色（在现有值上微调为更沉稳的企业级色）：

| 令牌 | 现值 | 目标值 | 说明 |
|---|---|---|---|
| `--app-accent` | `#1a56db` | `#1a56db`（保留） | 主色不变，保证品牌连续性 |
| `--app-accent-hover` | 派生 | `#1447c0` | 新增显式令牌 |
| `--app-accent-active` | — | `#0f3ba6` | 新增 |
| `--app-accent-soft` | 派生 | `#eef3fe` | 浅底（选中态/标签） |
| `--app-success` | `#16a34a` | `#15803d` | 降饱和 |
| `--app-warning` | `#d97706` | `#b45309` | 降饱和 |
| `--app-error` | `#dc2626` | `#b91c1c` | 沉稳红 |

> **回归提示**：`--app-text`（`#1f2937 → #1d2939`）、`--app-text-muted`（`#6b7280 → #667085`）的微调会全局生效，必须在 foundation 阶段做 1440/768 截图对比。

### 3.3 排版比例

| 令牌 | 字号 | 行高 | 字重 | 用途 |
|---|---|---|---|---|
| `--text-xs` | 12px | 1.5 | 400 | 元信息、时间戳、计数 |
| `--text-sm` | 13px | 1.5 | 400/500 | 按钮、列表项、表单 |
| `--text-base` | 14px | 1.6 | 400 | 正文、消息体 |
| `--text-md` | 15px | 1.5 | 600 | 卡片标题、区块标题 |
| `--text-lg` | 18px | 1.4 | 600 | 页面小节标题 |
| `--text-xl` | 22px | 1.3 | 700 | 页面主标题（个人空间） |
| `--text-2xl` | 26px | 1.25 | 700 | 空态/Hero 标题 |
| `--text-3xl` | 30px | 1.2 | 700 | 主页主标题 |

### 3.4 间距 / 圆角 / 阴影 / 层级

- 间距沿用现有 `--space-xs(4) / sm(8) / md(12) / lg(16) / xl(24) / 2xl(32)`，新增 `--space-3xl(48)`。
- 圆角：`--radius-sm 6 / md 8 / lg 12 / xl 16`；胶囊 `999px`。
- 阴影（三级语义化）：
  - `--shadow-1`：`0 1px 2px rgba(16,24,40,.05)`（卡片静置）
  - `--shadow-2`：`0 4px 8px -2px rgba(16,24,40,.08), 0 2px 4px -2px rgba(16,24,40,.04)`（hover / 下拉）
  - `--shadow-3`：`0 12px 24px -4px rgba(16,24,40,.12)`（Modal / 悬浮输入卡）
- 焦点环：`--ring: 0 0 0 3px color-mix(in srgb, var(--app-accent) 24%, transparent)` + `outline: none`。
- 层级沿用 `--z-header 100 / dropdown 50 / modal 200 / toast 300`；**新增 `--z-popover 150`**（介于 modal 与 dropdown 之间，portal 后不再受裁剪影响）。

### 3.5 控件尺寸与状态

| 控件 | sm | md（默认） | lg |
|---|---|---|---|
| Button 高度 | 28px | 34px | 40px |
| IconButton | 28×28 | 32×32 | 36×36 |
| Input / Select 触发器 | 32px | 36px | 40px |
| 字号 | 12px | 13px | 14px |
| 内边距 | 0 10px | 0 14px | 0 18px |

Variant：`primary`（实心主色）/ `secondary`（白底 + 边框）/ `ghost`（透明底，hover 出底色）/ `danger`（错误色）/ `link`。
状态：`hover` / `active`（按压缩微 + 加深）/ `focus-visible`（`--ring`）/ `disabled`（`opacity .55` + `cursor not-allowed`）/ `loading`（内置 Spinner + 禁用点击 + `aria-busy`）。

### 3.6 关键决策

| # | 决策 | 理由 |
|---|---|---|
| D1 | 零依赖自建原语，不引 Radix/antd/MUI | 体积可控、与现有令牌一致、无升级负担；已有 `useFocusTrap` 可复用 |
| D2 | **保留** `html{font-size:14px}`，新代码一律用 px 令牌，rem 债单独记录、不在本轮纠正 | 改根字号会使全站 rem 尺寸漂移，风险远大于收益 |
| D3 | 卡片大色块 → 白底 + 小尺寸渐变图标块（48×48，`--radius-lg`） | 用户已确认；更接近企业级控制台观感 |
| D4 | 样式分层为 4 文件，不引入 CSS Modules | 现有 1915 行全局类无法一次性模块化；分层 + 命名前缀 `da-` 是改造成本最低的可控路径 |
| D5 | 原语与旧类短期共存，规则："新代码只用原语，旧代码碰到再迁" | 避免大爆炸式重构导致视觉回归 |
| D6 | 主页新增区块复用既有 `GET /v1/stats/overview`（`api/stats.ts`），只读不新增后端接口 | 不动 API 契约 |

### 3.7 栅格与断点

- 页面容器统一 `max-width: var(--container-page, 1200px); margin-inline: auto; padding-inline: 24px`（废弃主页 `padding: 0 10%`）。
- 断点沿用现有三档：`≤1100`（笔记本）/ `≤900`（平板）/ `≤640`（手机），新增 `≥1600` 时不放大容器（保持 1200 可读宽度）。
- 工作台三栏：侧栏 264px（≤1100 时 240px，≤900 时抽屉化），预览面板展开 50%（min 360px）。

---

## 4. 架构改造

### 4.1 样式文件分层（`src/styles/`）

| 文件 | 职责 | 来源 |
|---|---|---|
| `tokens.css` | `:root` 设计令牌：颜色阶梯、字体层级、间距、圆角、阴影、层级、动效时长；含 `[data-theme="dark"]` 与 `[data-density="compact"]` 覆盖 | `demo.css:2-50` 扩充 |
| `base.css` | reset、body 排版、全局 `:focus-visible`、滚动条、`prefers-reduced-motion`、markdown 排版（`.markdown-body`） | `demo.css:1-52` + `index.css:79-114` |
| `layout.css` | 顶栏、三栏骨架、面板开合、阅读列、响应式断点 | `demo.css` 中 `.app-header` / `.page-detail` / `.panel-*` / `@media` |
| `components.css` | 尚未迁移到原语的遗留组件类（按钮、卡片、标签、分页、播放器、代码视图），前缀统一 `da-` | `demo.css` 其余部分 |
| `src/index.css` | 仅保留 `@import 'tailwindcss'` + `tokens/base/layout/components` 顺序导入 + `@theme inline` 映射 | 现有 `index.css` |

**清理项**（foundation 阶段必须完成）：删除全部 `.page-detail.drawio-layout*` 与 `.video-layout*` 规则及其响应式分支；`:not(.drawio-layout)` 化简为直接规则；删除旧气泡类 `.msg-user/.msg-ai/.msg-system(旧)/.msg-*-label/.msg-ai-label-dot`（先 grep 确认零引用）。

### 4.2 组件原语清单（`src/components/ui/`，零依赖）

| 组件 | 核心 props（TS） | 说明 |
|---|---|---|
| `Button` | `variant: 'primary'\|'secondary'\|'ghost'\|'danger'\|'link'`、`size:'sm'\|'md'\|'lg'`、`loading?: boolean`、`icon?: ReactNode`、`fullWidth?: boolean` | 内置 active/disabled/loading 态 |
| `IconButton` | `icon`、`label`（必填，`aria-label`）、`variant`、`size`、`active?` | 图标按钮统一 1:1 |
| `Tooltip` | `content`、`placement?: 'top'\|'bottom'\|'left'\|'right'`、`delay?: number` | hover + focus 触发，`aria-describedby`，延迟 150ms |
| `Select` | `value`、`onChange`、`options: {value,label,description?}[]`、`disabled?`、`size?`、`placeholder?` | 受控 Popover：`role=listbox/option`、`aria-expanded`、Esc 关闭、外点关闭、↑↓ 导航、Enter 选中、portal 到 body |
| `Menu` | `trigger: ReactNode`、`items: {key,label,icon?,danger?,onSelect}[]` | 同上交互契约，用于会话行"更多" |
| `Tabs` | `items: {key,label,count?}[]`、`value`、`onChange`、`variant?: 'underline'\|'pill'` | `role=tablist/tab`，←→ 导航 |
| `Badge` | `tone:'neutral'\|'accent'\|'success'\|'warning'\|'error'`、`size?`、`dot?` | 状态与计数 |
| `Skeleton` | `variant:'text'\|'rect'\|'circle'`、`width?`、`height?`、`lines?` | 加载占位（替代所有"文字 + spinner"） |
| `EmptyState` | `icon?`、`title`、`description?`、`action?: ReactNode` | 统一空态（插图 + 文案 + 行动） |
| `Input` / `SearchInput` | `size`、`prefix?: ReactNode`、`clearable?`、`status?: 'error'` | 表单输入统一 |
| `Card` | `padding?: 'none'\|'sm'\|'md'\|'lg'`、`hoverable?`、`onClick?` | 卡片容器（主页/空间/面板通用） |
| `Divider` / `SegmentedControl` | — | 分隔与视图切换（预览面板"预览/源码/文件"） |

实现约束：
- 全部为**纯函数组件 + 前向组合**，不引第三方；键盘与 aria 逻辑抽到 `src/components/ui/hooks/`（复用 `src/hooks/useFocusTrap` 思路，新增 `useDismiss`（Esc+外点）、`usePopoverPosition`）。
- 每个原语文件 ≤ 120 行；样式写在 `styles/components.css` 的 `da-` 前缀类中（不引 CSS-in-JS）。
- `Select`/`Menu` 必须 `createPortal` 到 `document.body`，彻底解决 `z-index:50 < modal:200` 与父容器 `overflow:hidden` 裁剪问题。

### 4.3 迁移策略

1. 新代码 **只** 用 `ui/` 原语；旧全局类仅在"未触及的旧代码"中保留。
2. 每迁移一个页面，删除其对应的旧类（先在 `components.css` 中标记 `/* @deprecated 待迁移 */`）。
3. 不允许在同一组件内混用"原语 + 旧类"表达同一控件语义。

---

## 5. 页面改造规格

### 5.1 顶栏（`shared/AppHeader.tsx`）

- 高度 56 → **60px**；`sticky` + `--gray-50` 半透明底 + `backdrop-filter: blur(8px)` + 底部 1px 边框（`--gray-200`）。
- 左：Logo（28×28 渐变圆角块 + 产品名）+ 面包屑（`/` + 当前模块名，模块名可点击返回模块首页）。
- 右（**新增，填补当前空白**）：环境/版本 `Badge`（取自 `import.meta.env`，仅非生产显示）· 帮助入口 IconButton（外链文档）· 用户身份 Chip（头像圆 + `authStore.guipUser.loginName`，窄屏只留头像）。
- ≤900px：隐藏面包屑与版本 Badge，保留 Logo + 用户头像。

### 5.2 主页（`modules/home/HomePage.tsx`）

- 容器：`max-width: var(--container-page)` + `padding-inline: 24px`，弃用 `padding: 0 10%`。
- Hero：标题 30px/700（`--text-3xl`）+ 副标题 14px（`--gray-500`），左对齐（不再强制居中，居中仅用于空态）。
- **模块卡片重构（用户已确认：降级为小图标块）**：
  - 结构：白底 `Card`（`--radius-xl` + `--shadow-1`，hover `--shadow-2` + `translateY(-2px)`）→ 48×48 渐变图标块（`--radius-lg`，能力域色 `icon-ui/icon-drawio/icon-video`）→ 标题 15px/600 → 副标题 12px（`--gray-500`）→ 描述 13px 2 行截断 → 底部：能力 `Badge` 组 + 右侧「进入 →」。
  - 布局：`repeat(auto-fill, minmax(280px, 1fr))`，gap 20px；弃用固定 2×2 与 `max-height:68vh`。
  - 整卡可点击 + **补 `onKeyDown`（Enter/Space）**（修 §2.5 真实 bug），`aria-label="进入{模块}"`。
- **新增区块 A「继续上次」**：取 `sessionStore` 中 `last_active_at` top3 会话（跨模块），卡片显示模块图标 + 标题 + 相对时间 + 轮次；无会话时整块不渲染。
- **新增区块 B「使用概览」**：只读调用 `getModuleStatsOverview()`（`src/api/stats.ts` 已存在），三个统计条（进入次数 / 会话数 / 对话轮数）+ per-module 小计；接口失败时**整块静默隐藏**（不阻塞主页）。
- 个人空间卡片：与能力域卡片同构，但加"作品管理"语义 `Badge`，排在末位。

### 5.3 会话侧栏（`modules/workspace/SessionHistory.tsx`）

- 头部：`Button(primary, fullWidth)` 新建会话 + 标题行「历史会话」+ 刷新 IconButton。
- **新增**：`SearchInput`（本地按标题过滤）+ 时间分组（今天 / 7 天内 / 更早）+ 行内 `Menu`（重命名 / 关闭 / 删除 —— 重命名与删除需后端能力确认，若无接口则该期只做"关闭"，其余置灰）。
- 列表项：状态圆点 + 标题（2 行截断）+ 元信息行（相对时间 · N 轮）+ hover 显示更多按钮；选中态沿用现有 `inset 3px 0 0 accent` 视觉。
- 语义：`ul/li` + `role="listbox"/"option"` + `aria-selected`。
- 加载态：`Skeleton` 3~5 行；空态：`EmptyState`（插图 + "暂无会话" + 新建行动按钮）。
- Footer：身份 Chip + 会话总数 `Badge`。

### 5.4 工作区

- **chat-header**：标题行（会话标题，可编辑占位）+ 元信息行（`Badge` 组：模型 / 执行策略 / 轮次数 / 连接状态）；右侧 `IconButton` 组（文件、预览面板开关）。
- **消息流**（保留现有居中 860px 阅读列 + 无气泡助手排版）：
  - 助手消息：`msg-agent-head` 增加 hover 显示的时间戳与"复制" IconButton（复用 `Tooltip`）。
  - 代码块：`.markdown-body pre` 加语言标签 + 右上角复制按钮（新增 CSS + 一个 `CodeBlock` 组件，`react-markdown` 的 `components` 覆盖）。
  - 用户消息：保持右侧气泡，失败轮的「编辑」按钮改 `Button(danger, size=sm)`。
- **输入栏**：保留悬浮卡视觉；工具行（模型 / 策略 / 上传）改 `Select` + `Button(ghost)`；发送/中断改 `IconButton`；**修 `InputBar.tsx:185` 的 `var(--error)` 令牌错误**；补字数上限提示（`MAX_INPUT_LENGTH` 接近时显示）。
- **预览面板**（`ArtifactPreview.tsx`）：头部改 `SegmentedControl`（预览 / 源码 / 文件）+ 右侧 IconButton 组（下载 / 收起）；多轮切换改 `Tabs(variant=pill)`，移除内联 `color-mix` 选中态样式；空态改 `EmptyState`。

### 5.5 个人空间（`modules/space/SpacePage.tsx`）

- 缩略图升级为**真实内容**：`image/svg+xml` 直接内联渲染；`text/html` 用缩放 `iframe`（`transform: scale(.25)` + `pointer-events:none` 快照）；`video/*` 用 `<video preload="metadata">` 首帧 poster；失败回退渐变图标块。
- 工具栏：搜索框 + 排序 `Select`（最近 / 名称）+ 视图切换（网格 / 列表，可选）。
- 加载态：`Skeleton` 网格（复用卡片尺寸）；空态：`EmptyState`。
- 分页：`ellipsis` 分页器（当前页居中，最多 7 个按钮 + 首尾页 + 总数信息），改 `Button` 变体实现。
- 预览模态：底部按钮改 `Button`（移除手写 `border-white/40` 与 `preview-modal-close`），标题栏显示名称 + 类型 `Badge`。

### 5.6 全局反馈层

- `Toaster`：保留 aria 结构，配色改用语义令牌（现用 `sky/emerald/red/amber-500/10`，与中性主题不完全一致）→ 统一为 `surface` 底 + 语义左边框 + 语义图标。
- `ErrorBanner`：改 `Badge(tone=error)` 视觉 + 关闭 IconButton，保持现有 store 行为。
- 所有"加载中…"文案位统一替换为 `Skeleton` 或 `Button(loading)`。

---

## 6. 主题与密度

- **暗色**：在 `tokens.css` 的 `[data-theme="dark"]` 下重定义 `--gray-*`（反向：25↔900）与 `--app-surface/page/border/text`；恒深色块（`--player-*`、`--code-*`）保持不变。新增 `src/hooks/useTheme.ts`（localStorage `design-agent.theme` + 跟随 `prefers-color-scheme`，默认亮色），顶栏提供切换 IconButton。
- **密度**：`[data-density="compact"]` 覆盖 `--space-*`（×0.75）与控件高度令牌；切换入口放在顶栏用户菜单。

---

## 7. 分阶段实施计划与 OpenSpec 拆分

| # | Change ID | 范围 | 依赖 | 验收要点 |
|---|---|---|---|---|
| 1 | `refactor-frontend-style-foundation` | §4.1 样式分层、死代码清理、令牌扩充（中性阶/字体层级/阴影/ring）、`:focus-visible` + reduced-motion、修 `InputBar` 令牌名 | 无 | 构建通过；截图无视觉漂移；`drawio-layout` 零残留 |
| 2 | `add-frontend-ui-primitives` | §4.2 十二个原语 + hooks（useDismiss/usePopoverPosition）；迁移模型/策略下拉为 `Select`；按钮类首批迁移 | 1 | 构建通过；下拉 Esc/外点/方向键可用；portal 不被裁剪 |
| 3 | `redesign-frontend-home-and-shell` | §5.1 顶栏 + §5.2 主页（卡片重构 / 继续上次 / 使用概览 / 键盘可进入） | 2 | 主页键盘可进入；stats 接口失败时静默隐藏；1440/768 无溢出 |
| 4 | `redesign-frontend-workspace` | §5.4 工作区（header 元信息 / 消息时间戳与复制 / 代码块增强 / 输入栏工具 / 预览面板分段） + §5.3 侧栏 | 2 | 工作台三栏无错位；消息交互不回归；会话列表键盘可选中 |
| 5 | `redesign-frontend-space` | §5.5 个人空间（真实缩略图 / 搜索排序 / 骨架屏 / ellipsis 分页 / 模态按钮） | 2 | 三类产物缩略图正常；分页 >10 页不爆；预览模态可用 |
| 6 | `add-frontend-theme-density-a11y` | §6 暗色 + 密度 + a11y 收尾（列表语义、走查） | 3/4/5 | 暗色无对比度问题；reduced-motion 生效；键盘走查通过 |

> 实施顺序：1 → 2 →（3、4、5 可并行，建议按主页→工作区→空间）→ 6。每个 change 独立 `openspec validate`，独立构建验证。

---

## 8. 涉及文件总表

| 阶段 | 文件 | 动作 |
|---|---|---|
| 1 | `src/styles/{tokens,base,layout,components}.css` | 新增（由 `demo.css` 拆分） |
| 1 | `src/styles/demo.css` | 删除（内容迁移完毕且死代码清理后） |
| 1 | `src/index.css` | 改（仅保留 tailwind + 顺序导入 + @theme） |
| 1 | `src/components/Chat/InputBar.tsx:185` | 改（令牌名） |
| 2 | `src/components/ui/*`（Button/IconButton/Tooltip/Select/Menu/Tabs/Badge/Skeleton/EmptyState/Input/SearchInput/Card/Divider/SegmentedControl/index.ts） | 新增 |
| 2 | `src/components/ui/hooks/{useDismiss,usePopoverPosition}.ts` | 新增 |
| 2 | `src/modules/workspace/ModelSelector.tsx`、`src/components/Chat/PolicySelector.tsx` | 改（下拉 → `Select`） |
| 3 | `src/shared/AppHeader.tsx`、`src/modules/home/HomePage.tsx` | 改 |
| 3 | `src/hooks/useTheme.ts`（主题 hook 提前落地，UI 入口在 6） | 新增（可选） |
| 4 | `src/modules/workspace/{SessionHistory,ModuleWorkspacePage,ChatView,MessageBubble,ArtifactPreview,StartView}.tsx`、`src/components/Chat/InputBar.tsx` | 改 |
| 5 | `src/modules/space/SpacePage.tsx`、`src/components/Artifact/*` | 改 |
| 6 | `src/styles/tokens.css`、`src/App.tsx`、`src/shared/AppHeader.tsx` | 改 |
| 全局 | `src/components/Common/{Toaster,ErrorBanner}.tsx` | 改（随阶段 4/5 顺带） |

**明确不改**：`src/router.tsx`（basename `/design_agent/`）、`src/platform/registry.tsx`（能力域清单数据结构，仅复用）、`src/store/*`、`src/api/*`、任何后端代码。

---

## 9. 风险与回滚

| 风险 | 缓解 |
|---|---|
| 拆分 1915 行 CSS 造成视觉漂移 | 分层时"先搬运、后清理"：第 1 步保持选择器与声明逐字不变，只搬文件；清理死代码与重复规则作为独立提交，前后截图对比 |
| 基础令牌微调（`--app-text` 等）全局生效 | 集中在 change 1 一次改完并截图回归，后续 change 不再动基础令牌 |
| 新旧样式共存期混乱 | §4.3 三条迁移纪律；`components.css` 中待迁移类统一 `/* @deprecated */` 注释 |
| 原语实现引入可访问性回归 | 每个交互原语（Select/Menu/Tabs）至少手工验证：Tab 进入、方向键、Esc、Enter/Space、读屏 aria 状态 |
| 主页依赖 stats 接口 | 失败静默隐藏整块，绝不阻塞渲染（与既有埋点 fire-and-forget 一致） |
| 个人空间真实缩略图性能（iframe 快照） | 限制同屏 iframe ≤ 12 个 + `loading="lazy"`；不达标则回退渐变块（保留回退路径） |
| 产物体积 | 零依赖自建，原语总量目标 < 10KB gzip；每阶段 build 后比对产物体积 |

**回滚**：每个 change 独立提交，回滚粒度 = 单个 change；`styles/` 分层后若需回退，恢复 `demo.css` 单文件即可（拆分不改变选择器语义）。

---

## 10. 测试与验收

**环境约束**：所有构建、lint、测试必须在**既有 Docker 镜像**内执行（前端镜像或含 Node 的既有镜像），禁止宿主机裸跑、禁止为测试重建基础镜像。容器内前端源码若为只读挂载，构建前需确认可写 `node_modules/.vite` 与 `dist`（必要时挂可写工作目录）。

每阶段统一门禁：

1. `npm run lint`（`--max-warnings 0`）通过 —— 注：`src/hooks/useSessionList.ts:52` 存在**既有** `'err' unused` 报错，属历史债务；若门禁因此失败，需先与用户确认是否顺手修复（默认不动无关文件）。
2. `npm run build`（`tsc -b && vite build`）通过，产物体积无异常增长。
3. 冒烟路径（浏览器）：`/design_agent/` → 主页 → `/ui` → 新建会话 → 发送消息 → 展开预览 → `/space` → `/drawio` → `/video`。
4. 断点截图：1440 / 1280 / 768 三档，与上一阶段对比无意外漂移。
5. 可访问性抽查：Tab 焦点环可见；Esc 关闭下拉/弹窗；`prefers-reduced-motion: reduce` 下动画停止。
6. 无控制台报错与 React key 警告。

---

## 11. 决策记录（用户已确认）

| 项 | 结论 |
|---|---|
| UI 底座 | 零依赖自建 `src/components/ui/`（不引 Radix/antd/MUI） |
| 卡片视觉 | 大色块渐变 → 白底卡片 + 48×48 小渐变图标块 |
| 附加项 | 暗色主题、可访问性修复、密度切换、个人空间真实缩略图 —— **全部实施** |
| 流程 | 详细方案（本文件）→ 分阶段落成 OpenSpec change → 再实施 |
| 约束 | 构建/测试在既有 Docker 镜像内；不改路由 basename 与 API 契约 |
