#!/bin/sh
# =============================================================================
# OpenHarness Session Frontend - container entrypoint.
# Renders the nginx template with configurable session-service coordinates,
# then runs nginx. This makes the frontend image fully standalone: it can be
# pointed at any session-service (compose service, remote host, k8s Service,
# ...) WITHOUT rebuilding the image.
# =============================================================================
set -e

# Defaults so the image works out-of-the-box inside docker-compose,
# where the backend service is named `session` and listens on 8001.
export SESSION_HOST="${SESSION_HOST:-session}"
export SESSION_PORT="${SESSION_PORT:-8001}"

# 「人物场景视频」视图内嵌链接（.env 的 PERSON_SCENE_VIDEO_URL；空 = 未配置，
# 前端展示配置缺失提示）。链接经 envsubst 渲染进运行时配置脚本
# （location = /runtime-config.js 输出 window.__APP_CONFIG__）。
export PERSON_SCENE_VIDEO_URL="${PERSON_SCENE_VIDEO_URL:-}"
# 站内 CSP 的 frame-src 放行来源（模板：frame-src ${PERSON_SCENE_VIDEO_ORIGIN}）：
# 必须**始终包含 'self'** —— 产物预览（工作台 iframe / 个人空间缩略图 / 收藏
# 弹窗）全部是同源 iframe，靠 frame-src 放行；frame-src 一旦显式声明就不再回落
# default-src，漏掉 'self' 会把所有同源预览一并拦掉（浏览器报 "Refused to frame
# '…/v1/sessions/…/artifact?mode=stream' … frame-src <人物场景视频 origin>"，
# 表现为渲染图全空白）。配置了链接时在其后追加该链接 origin（剥掉 path，如
# http://localhost:3000/ → http://localhost:3000）。
if [ -n "${PERSON_SCENE_VIDEO_URL}" ]; then
  PERSON_SCENE_VIDEO_ORIGIN="'self' $(printf '%s' "${PERSON_SCENE_VIDEO_URL}" | sed -E 's#^([a-zA-Z][a-zA-Z0-9+.-]*://[^/]+).*#\1#')"
else
  PERSON_SCENE_VIDEO_ORIGIN="'self'"
fi
export PERSON_SCENE_VIDEO_ORIGIN

# Substitute ONLY our vars; nginx's own $variables ($host, $http_upgrade, ...)
# must stay literal, so we pass an explicit variable list to envsubst.
envsubst '${SESSION_HOST} ${SESSION_PORT} ${PERSON_SCENE_VIDEO_URL} ${PERSON_SCENE_VIDEO_ORIGIN}' \
    < /etc/nginx/templates/app.conf.template \
    > /etc/nginx/conf.d/app.conf

# Fail fast on a bad rendered config.
nginx -t

exec nginx -g 'daemon off;'
