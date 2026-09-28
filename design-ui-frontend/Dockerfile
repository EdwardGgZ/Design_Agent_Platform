# =============================================================================
# UI 原型设计前端镜像（独立拆分版）
#
# 本目录自成一套：自己的 Dockerfile、自己的镜像名、自己的 compose，
# 不依赖平台仓库的任何后端代码，镜像与平台的 design-agent-frontend 相互独立。
#
# 容器外构建模式 —— dist/ 在本机构建，镜像只封装 nginx 运行时：
#   ① 构建产物：npm ci && npm run build          （产出 dist/）
#   ② 构建镜像：docker build -t design-agent-ui-frontend:latest .
#
# 运行（SESSION_HOST/SESSION_PORT 指向要对接的后端 REST+WS 地址）：
#   docker run -d -p 5176:80 --network design-agent-platform_default \
#     -e SESSION_HOST=backend -e SESSION_PORT=8001 \
#     design-agent-ui-frontend:latest
#
# 开发调试：-v $(pwd)/dist:/usr/share/nginx/html 挂载产物，改完 npm run build
# 即生效，无需重建镜像。
#
# 入口前缀不在这里：它构建期就写进了产物（vite base，见 vite.config.ts）。
# 网关剥掉 /design_ui/ 后转发到本容器，容器内 nginx 看到的始终是根路径。
# =============================================================================
FROM nginx:alpine

# gettext 提供 envsubst 渲染可配置上游；apk 源换清华镜像（官方源网络不稳定）
RUN sed -i 's|dl-cdn.alpinelinux.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apk/repositories \
    && apk add --no-cache gettext tzdata \
    && cp /usr/share/zoneinfo/Asia/Shanghai /etc/localtime \
    && rm -f /etc/nginx/conf.d/default.conf

# 系统时区固定为北京（镜像自带，迁移不依赖宿主机 zoneinfo）
ENV TZ=Asia/Shanghai

# nginx 模板（SESSION_HOST/PORT 运行时经 envsubst 注入，安全头见模板）
COPY nginx.conf.template /etc/nginx/templates/app.conf.template
COPY --chmod=755 docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

# 静态产物（开发调试时用 -v $(pwd)/dist:/usr/share/nginx/html 覆盖）
COPY dist /usr/share/nginx/html

EXPOSE 80

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1/ || exit 1

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
