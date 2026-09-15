<!-- 最后更新：2026-08-18 -->

# design-agent-frontend

设计智能体平台前端（React 18 + TypeScript + Vite 6 + Zustand 5 + Tailwind v4）。
以「平台 + 能力域」架构承载三个设计类智能体，**全部为 GA、统一走真实
session-service 会话通道**：

| 能力域 | 路由 | session_type | 产物媒体 |
| --- | --- | --- | --- |
| 网页原型界面生成助手 | `/ui` | `design-taste-frontend` | HTML |
| Drawio 设计 | `/drawio` | `drawio-skill` | SVG |
| 文本生成视频 | `/video` | `hyperframes` | MP4 |

> 所有页面/资源/API 统一挂在 `/design_agent/` 前缀下（vite `base` 与生产网关
> 一致）。后端端口不发布到宿主机，无 dev proxy；本地调试走生产链路
> （`design-frontend` nginx 同源反代到 `backend:8001`）。

## 平台架构

- **AgentRegistry**（`src/platform/registry.tsx`）：唯一的能力域清单。主页模块
  卡片、路由表、个人空间 tab 全部由注册表派生；新增能力域只需注册一个
  `AgentDescriptor`，零路由/零布局改动。
- **SessionServiceAdapter**（`src/platform/sessionServiceAdapter.ts`）：三个能力域
  复用同一真实会话适配器，仅产物媒体类型不同（`text/html` / `image/svg+xml` /
  `video/mp4`）——会话创建、WS 流式对话、轮次历史、产物预览、审批流全部同构。
- **认证与身份**：登录名按 URL `?User=xxx` > GUIP SDK 两级实时解析（
  `initGuipUser`，纯内存不落盘，刷新即重新解析），只注入 `X-User-Login-Name`
  头（中文姓名 / 机构名不能进头，改随创建会话 body 传递）；两者都拿不到即
  无身份，入口阻断挂载且不发请求（不再降级 `local-dev`）。WS 握手无法携带
  自定义头，
  登录名走 query param 拼接。
- **WS 协议层**（`src/ws/`）：流式帧渲染（delta / tool_start / tool_end /
  todo / approval_request / turn_complete / turn_error）、断线重连（带
  `last_turn_index` 补发）、心跳 ping/pong、关闭码差异化状态机：`3001` COLD
  会话自动带 `resume=true` 重连唤醒、`4001` 无操作驱逐冻结自动重连（提交时
  唤醒）、`4430` 配额满不自动重连（手动 retry）、`4503` 容量满 / `4500`
  内部错误 / `4429` 限流各自有界重试（语义对齐 `src/utils/constants.ts`）。
- **个人空间**（`/space`）：收藏列表 + 用户/站点统计，聚合三个能力域产物。

## 目录结构

```
src/
├── platform/      AgentRegistry（能力域清单）+ SessionServiceAdapter + 类型契约
├── modules/       home（主页卡片）/ workspace（三能力域共用工作台）/ space（个人空间）
├── api/           REST 客户端（ky + 拦截器：client / health / sessions）
├── ws/            WS 协议层（WebSocketClient / protocol / useWebSocket）
├── store/         Zustand 仓（auth / session / conversation / ws / ui）
├── hooks/         useConversation / useSessionList / useTurnHistory / useApproval …
├── components/    Chat / Terminal / Approval / Artifact / Session / Layout / Settings …
├── shared/        AppHeader / 错误横幅 / 内联 SVG 图标
└── theme/         demo 设计令牌（CSS 变量）
```

## 路由

| 路径 | 页面 | 说明 |
| --- | --- | --- |
| `/` | 主页模块卡片 | 由 AgentRegistry 派生 |
| `/ui` · `/drawio` · `/video` | 能力域工作台 | 三栏布局：历史 / 对话 / 产物预览 |
| `/ui/:sid` 等 | 会话详情 | 同一页面，sid 由 sessionStore 持有 |
| `/space` | 个人空间 | 收藏 + 统计（API 聚合） |

## 本地开发

```bash
npm install
npm run lint       # eslint（--max-warnings 0）
npm run build      # tsc -b && vite build，产物在 dist/
```

> 已取消 dev proxy：backend 端口不发布到宿主机，`npm run dev` 无法直连后端。
> 本地联调统一走生产链路——`docker compose up -d backend design-frontend`
> 后访问 `http://localhost:5175`（或经网关 `http://localhost/design_agent/`）。

## Docker 镜像

镜像为**容器外构建模式**：`npm run build` 产出 `dist/`，`Dockerfile` 仅封装
`nginx:alpine` 运行时（`COPY dist` + `docker-entrypoint.sh` 用 envsubst 渲染
nginx 模板，`SESSION_HOST` / `SESSION_PORT` 可配置）。

```bash
# 先构建镜像（dist 在容器外构建，见上）
docker build -t design-agent-frontend:latest .

# compose 方式（自动拉起 backend 依赖），访问 http://localhost:5175
docker compose up -d design-frontend

# 独立运行，指向任意 backend
docker run -p 5175:80 -e SESSION_HOST=your-host -e SESSION_PORT=8001 \
  design-agent-frontend:latest
```

- 运行时 nginx 同源反代 REST + WebSocket 到 `SESSION_HOST:SESSION_PORT`
  （默认 `backend:8001`），浏览器侧无 CORS 问题；WS 升级、长连接超时（3600s）、
  安全头（CSP / X-Frame-Options / Referrer-Policy 等）已在模板内置。
- 开发调试：`docker run -p 5175:80 -v $(pwd)/dist:/usr/share/nginx/html ...`，
  改源码 → `npm run build` → 容器即时生效，无需重建镜像。

## 生产网关

对外入口建议使用根目录 `docker-compose-gateway.yml`（nginx :80）：

- `http://<host>/design_agent/` → 平台首页（剥离前缀转发到 :5175）
- `http://<host>/design_agent/v1/**` → API / WebSocket（同源，无 CORS）
- 未带前缀的请求一律 404（严格隔离，入口即约束）
