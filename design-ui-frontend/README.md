# design-ui-frontend

**网页原型界面生成助手**的前端 —— 从设计智能体平台拆分出来的独立工程。
自带 Dockerfile 与 compose，独立构建、独立镜像、独立起停，**不含任何后端代码**。

| 项 | 值 |
| --- | --- |
| 入口前缀 | `/design_ui/`（vite `base`，见 [vite.config.ts](vite.config.ts)） |
| 对外地址 | 经平台网关 `http://<host>:8848/design_ui/`；容器自身发布 `5176:80` |
| 镜像 | `design-agent-ui-frontend:latest`（[Dockerfile](Dockerfile)） |
| 目标架构 | **`linux/amd64`** —— 构建时必须带 `--platform linux/amd64`（见下） |
| 容器名 | `design-ui-frontend` |
| 对接后端 | `SESSION_HOST:SESSION_PORT`（默认 `backend:8001`），容器内 nginx 同源反代，浏览器侧无 CORS |
| 技术栈 | React 18 + TypeScript + Vite 6 + Zustand 5 + Tailwind v4 |

## 构建

```bash
npm ci
npm run build        # tsc -b && vite build → dist/
docker build --platform linux/amd64 -t design-agent-ui-frontend:latest .
```

`dist/` 是**容器外构建**的：镜像只封装 `nginx:alpine` 运行时（`COPY dist` +
entrypoint 用 envsubst 渲染 nginx 模板）。所以构建镜像前必须先 `npm run build`。

> **⚠️ `--platform linux/amd64` 不能省。** 目标服务器是 amd64；在 Apple Silicon 上不加
> 这个参数会构出 arm64 镜像，部署时报
> `The requested image's platform (linux/arm64) does not match the detected host platform (linux/amd64/v4)`。
> `dist/` 与架构无关，换平台不需要重新 `npm run build`。

> 构建机连不上 Docker Hub 时（`registry-1.docker.io` 被墙/污染），基础镜像改从镜像源取，
> **并确认拿到的是 amd64**：
>
> ```bash
> docker image rm -f $(docker images -q nginx) 2>/dev/null   # 先清掉本地可能存在的 arm64 副本
> docker pull --platform linux/amd64 docker.m.daocloud.io/library/nginx:alpine
> docker tag docker.m.daocloud.io/library/nginx:alpine nginx:alpine
> docker image inspect nginx:alpine --format '{{.Os}}/{{.Architecture}}'   # 必须 linux/amd64
> ```
>
> 本地已有同名 tag 时，`docker pull` 会以「已是最新」为由**忽略 `--platform`**（实测踩过），
> 所以要先清干净；仍拿不到就按 amd64 的 manifest digest 直接拉：
> `docker pull <镜像源>/library/nginx@sha256:<amd64 摘要>`。

## 运行

```bash
# compose（推荐）：本目录的 docker-compose.yml，只有这一个服务
# 注意：compose 只「运行」不「构建」（没有 build: 段，pull_policy: never）——
# 镜像必须先 build 好或 docker load 进来，否则会直接报 not found。
docker compose up -d

# 或不用 compose
docker run -d --name design-ui-frontend -p 5176:80 \
  --network design-agent-platform_default \
  -e SESSION_HOST=backend -e SESSION_PORT=8001 \
  design-agent-ui-frontend:latest
```

后端不在默认位置时，覆盖三个变量即可：

```bash
SESSION_HOST=10.0.0.9 SESSION_PORT=8001 BACKEND_NETWORK=my-backend-net docker compose up -d
```

- 后端地址是**容器内**解析的（nginx 反代），不是浏览器直连，所以填的是容器网络里
  可达的名字/IP。
- 启动即校验：entrypoint 先跑 `nginx -t`，模板渲染失败或上游地址无法解析会直接
  拒绝启动并打印原因 —— 不会出现「容器起来了但所有接口 502」。

## 离线部署（目标服务器无外网）

镜像构建里 `apk add gettext tzdata` 需要联网，**服务器上构建不了**。在能构建的机器上
导出、传过去、载入：

```bash
# 构建机：关掉 provenance/sbom，产出经典单镜像（老版本 docker 也 load 得进去）
docker build --platform linux/amd64 --provenance=false --sbom=false \
  -t design-agent-ui-frontend:latest .
docker save design-agent-ui-frontend:latest | gzip > design-agent-ui-frontend-image.tar.gz

# 服务器
gzip -dc design-agent-ui-frontend-image.tar.gz | docker load
cd design-ui-frontend && docker compose up -d
```

本目录下已带一份构建好的：`design-agent-ui-frontend-image-2026-09-23.tar.gz`（28M，
含 v20.20.2 上构建的 `dist/`）。用它可以完全跳过服务器上的 node 与 apk。

## 与平台的关系

- **共用**：平台的后端（会话库 / 统计 / 收藏 / 容器池 / 并发额度全是同一份）。
  本服务只是给同一个后端换了一个入口前缀，不新增任何后端容量。
- **独立**：源码目录（本目录 vs 平台 `frontend/`）、镜像、容器、端口、compose 项目
  名全部与平台错开，可独立重启/回滚，`docker compose down` 不影响平台任何服务。
- **源码已分叉**：本目录自 2026-09-23 拆分后**独立演进**，与平台 `frontend/` 不再
  自动同步；两边的改动需要各自维护。
- 平台侧的网关配置（把 `/design_ui/` 路由到本服务）在平台的 `nginx/gateway.conf`，
  属平台仓库内容，不在本目录内。

## 换前缀

只改 [vite.config.ts](vite.config.ts) 里的 `BASE` 一处，重新构建即可。静态资源引用、
路由 basename、API/WS 基址都从它派生（`src/utils/constants.ts` 的 `API_BASE_PATH`
读的是 `import.meta.env.BASE_URL`）。改前缀时记得同步平台的网关路由。

## 开发

```bash
npm run dev          # vite dev server（注意：无 dev proxy，见下）
npm run lint         # eslint --max-warnings 0
npm run format
```

后端端口不发布到宿主机，dev server 无法直连后端；联调走容器链路 ——
`npm run build` 后用 `-v $(pwd)/dist:/usr/share/nginx/html` 挂载进容器，
改代码即时生效，无需重建镜像。

## 目录结构

```
src/
├── platform/      AgentRegistry（能力域清单）+ SessionServiceAdapter + 类型契约
├── modules/       home / workspace / space
├── api/           REST 客户端（ky + 拦截器：client / health / sessions）
├── ws/            WS 协议层（WebSocketClient / protocol / useWebSocket）
├── store/         Zustand 仓（auth / session / conversation / ws / ui）
├── hooks/         useConversation / useSessionList / useTurnHistory / useApproval …
├── components/    Chat / Terminal / Approval / Artifact / Session / Layout / Settings …
├── shared/        AppHeader / 错误横幅 / 内联 SVG 图标
└── utils/         常量（WS 关闭码、超时与重试预算、API_BASE_PATH）等
```
