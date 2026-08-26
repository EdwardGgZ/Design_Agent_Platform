# =============================================================================
# OpenHarness Design Agent 前端镜像（容器外构建模式）
# dist/ 在容器外构建（npm run build），镜像仅封装 nginx 运行时：
#   构建镜像：cd design-agent-frontend && npm run build && docker build -t openharness-design-frontend .
#   开发调试：docker run -p 5175:80 -v $(pwd)/dist:/usr/share/nginx/html \
#     -e SESSION_HOST=my-host -e SESSION_PORT=8001 openharness-design-frontend
#   改源码 → npm run build → 容器即时生效，无需重建镜像
# nginx 同源反代 session-service（SESSION_HOST/SESSION_PORT 可配置）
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
