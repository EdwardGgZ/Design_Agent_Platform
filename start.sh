#!/usr/bin/env bash
# =============================================================================
# Design Agent Platform 一键启停
#
# 按依赖顺序拉起三个 compose 栈（共 6 个容器）：
#   ① docker-compose.yml            postgres / minio / backend / 老前端(5175)
#   ② design-ui-frontend/           新前端(5176)
#   ③ docker-compose-gateway.yml    网关(8848)
#
# 顺序不是随便定的 —— 新前端的 compose 声明了「加入 design-agent-platform_default
# 网络，但我不创建它」（external: true）。平台栈没先起，网络不存在，它会直接
# 报 network not found 拒绝启动，不是起来了再报错。
# 网关放最后：它不认 docker 网络，只认宿主机端口（host.docker.internal），
# 前端没起时它返 502 而已，前端一起来自动就通。
#
# 用法：
#   ./start.sh              按顺序启动（已在运行的容器不动）
#   ./start.sh recreate     同上，但强制重建容器（改过 compose / 挂载后用它）
#   ./start.sh down         全部停止（反序）
#   ./start.sh restart      = down + up
#   ./start.sh status       查看 6 个容器状态 + 前端产物自检
#   ./start.sh logs [容器]   跟踪日志，不给名字默认跟网关
# =============================================================================
set -euo pipefail

# 切到脚本所在目录（= 仓库根）。三份 compose 的相对路径、以及平台栈读的 .env
# 都依赖这个 cwd；从别处执行也能正确工作。
cd "$(dirname "$0")"

COMPOSE_PLATFORM="docker-compose.yml"
COMPOSE_UI="design-ui-frontend/docker-compose.yml"
COMPOSE_GATEWAY="docker-compose-gateway.yml"

# 全部容器都有固定 container_name，可直接按名字查/操作
CONTAINERS=(
  openharness-postgres
  openharness-minio
  design-agent-backend
  openharness-design-frontend
  design-ui-frontend
  design-agent-gateway
)

# 挂了宿主机 dist 的两个前端：容器里的 index.html 就是宿主机构建产物，
# 没构建过 / 构建失败时挂载会把镜像里那份盖成空目录 → 403
MOUNTED_FRONTENDS=(openharness-design-frontend design-ui-frontend)

info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*"; }

dc() {  # dc <compose文件> <compose 子命令...>
  local file="$1"; shift
  docker compose -f "$file" "$@"
}

# 等容器进入 running（最多 60 秒）。后端必须先就绪：新前端的 entrypoint 会先
# 跑 nginx -t 预检，解析不到 backend 这个名字它直接拒绝启动。
wait_running() {
  local name="$1" waited=0
  printf '    等待 %s' "$name"
  until [ "$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null)" = "true" ]; do
    sleep 2; waited=$((waited + 2)); printf '.'
    if [ "$waited" -ge 60 ]; then
      printf '\n'; warn "$name 60 秒内没起来，看日志：docker logs $name"; return 1
    fi
  done
  printf ' 就绪\n'
}

# 前端产物自检：容器里没有 index.html 就一定 403（directory index forbidden）
check_frontends() {
  local name
  for name in "${MOUNTED_FRONTENDS[@]}"; do
    if docker exec "$name" test -f /usr/share/nginx/html/index.html 2>/dev/null; then
      printf '    %s: index.html 存在\n' "$name"
    else
      warn "$name 里没有 index.html —— 打开会 403"
      case "$name" in
        design-ui-frontend) warn "  → 去 design-ui-frontend/ 跑 npm run build; echo \$?" ;;
        *)                  warn "  → 去 frontend/ 跑 npm run build; echo \$?" ;;
      esac
    fi
  done
}

up() {
  docker info >/dev/null 2>&1 || { warn "docker 没在运行"; exit 1; }

  info "① 平台栈：postgres / minio / backend / 老前端(5175)"
  dc "$COMPOSE_PLATFORM" up -d "$@"
  wait_running design-agent-backend

  info "② 新前端：UI 原型(5176)"
  dc "$COMPOSE_UI" up -d "$@"

  info "③ 网关(8848)"
  dc "$COMPOSE_GATEWAY" up -d "$@"

  echo
  info "容器状态与前端自检"
  check_frontends

  echo
  info "入口（把 <服务器IP> 换成实际地址）"
  echo "    老前端  http://<服务器IP>:8848/design_agent/"
  echo "    新前端  http://<服务器IP>:8848/design_ui/"
  echo
  echo "    直连前端端口也通：5175（老）/ 5176（新），绕过网关"
}

down() {
  # 反序停：先撤最外层的入口，再撤依赖别人的
  info "① 停网关";   dc "$COMPOSE_GATEWAY" down
  info "② 停新前端"; dc "$COMPOSE_UI" down
  info "③ 停平台栈"; dc "$COMPOSE_PLATFORM" down
  echo
  warn "注意：oh-pool-* 容器不在这三份 compose 里 —— 它们是 backend 通过"
  warn "docker.sock 自己拉起来的，上面的 down 清不掉，要单独 docker rm -f"
  warn "另外本脚本从不加 -v：./data/postgres 是数据库本体，删了就没了"
}

status() {
  printf '%-30s %-10s %-10s %s\n' "容器" "状态" "健康" "宿主机端口"
  local c state health ports
  for c in "${CONTAINERS[@]}"; do
    state=$(docker inspect -f '{{.State.Status}}' "$c" 2>/dev/null || echo "不存在")
    health=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}-{{end}}' "$c" 2>/dev/null || echo "-")
    ports=$(docker inspect -f '{{range $p, $conf := .NetworkSettings.Ports}}{{if $conf}}{{(index $conf 0).HostPort}} {{end}}{{end}}' "$c" 2>/dev/null || echo "-")
    printf '%-30s %-10s %-10s %s\n' "$c" "$state" "$health" "${ports:-无}"
  done
  echo
  info "前端产物自检"
  check_frontends
}

case "${1:-up}" in
  up | "")   up ;;
  recreate)  up --force-recreate ;;
  down)      down ;;
  restart)   down; up ;;
  status|ps) status ;;
  logs)
    shift || true
    docker logs -f --tail 100 "${1:-design-agent-gateway}" ;;
  *)
    sed -n '3,22p' "$0"
    exit 1 ;;
esac
