#!/usr/bin/env bash
# =============================================================================
# design-ui-frontend 部署自检 —— 只读：不改任何文件、不重启任何容器
#
# 目的：定位「源码改了、页面没变」到底卡在哪一环。
#
# 用法（脚本放哪都行，会自动找项目根）：
#     bash diag-ui-frontend.sh
#     bash diag-ui-frontend.sh /path/to/Design_Agent_Platform-main
#     GW_PORT=8848 bash diag-ui-frontend.sh        # 网关端口非 8848 时覆盖
#
# 输出末尾有「判定」段，直接告诉你下一步该做什么。
# =============================================================================

set -u

MARK='返回工作台'          # 只存在于新版 AppHeader 里的字符串，用来判定新旧
CN=design-ui-frontend      # 容器名
GW_PORT="${GW_PORT:-8848}"

C_ON=$'\033[1;36m'; C_OK=$'\033[1;32m'; C_NO=$'\033[1;31m'; C_0=$'\033[0m'
hr()  { printf '\n%s===== %s =====%s\n' "$C_ON" "$*" "$C_0"; }
ok()  { printf '  %s[OK]%s %s\n' "$C_OK" "$C_0" "$*"; }
no()  { printf '  %s[!!]%s %s\n' "$C_NO" "$C_0" "$*"; }
inf() { printf '       %s\n' "$*"; }

# ---- 定位项目根 -------------------------------------------------------------
if [ $# -ge 1 ]; then ROOT="$1"; else ROOT="$(cd "$(dirname "$0")" && pwd)"; fi

if   [ -d "$ROOT/design-ui-frontend/dist" ]; then UI="$ROOT/design-ui-frontend"
elif [ -d "$ROOT/dist" ] && [ -f "$ROOT/docker-compose.yml" ]; then UI="$ROOT"
else
  printf '找不到 design-ui-frontend/dist。用法：bash %s /项目根路径\n' "$0"
  exit 1
fi
DIST="$UI/dist"
printf '项目根：%s\n前端目录：%s\n判定字符串：「%s」\n' "$ROOT" "$UI" "$MARK"

# =============================================================================
hr "① 源码 —— 改动在不在文件里、改的是哪个工程"
for f in "$UI/src/shared/AppHeader.tsx" "$ROOT/frontend/src/shared/AppHeader.tsx"; do
  [ -f "$f" ] || { no "$f 不存在"; continue; }
  n=$(grep -c "$MARK" "$f" 2>/dev/null || true)
  if [ "${n:-0}" -gt 0 ]; then
    ok "$f —— 命中 ${n} 处"
    grep -n "$MARK" "$f" | sed 's/^/       /'
  else
    no "$f —— 没有「$MARK」"
  fi
done

# =============================================================================
hr "② 宿主机 $DIST —— 构建产物"
if [ ! -d "$DIST" ]; then
  no "目录不存在 —— 从来没构建过（或构建输出到了别处）"
else
  inf "dist/ 时间戳：$(ls -ld "$DIST" | awk '{print $6, $7, $8}')"
  inf "dist/index.html 引用的 js："
  grep -o 'assets/[^"]*\.js' "$DIST/index.html" 2>/dev/null | sed 's/^/         /' || no "读不到 index.html"
  inf "dist/assets/ 全部文件："
  ls -la "$DIST/assets/" 2>/dev/null | tail -n +2 | sed 's/^/         /'
  hit=$(grep -rl "$MARK" "$DIST/assets/" 2>/dev/null || true)
  if [ -n "$hit" ]; then ok "含「$MARK」的文件："; printf '%s\n' "$hit" | sed 's/^/         /'
  else no "dist/assets/ 里没有任何文件含「$MARK」—— 这个 dist 是旧代码"; fi
fi

# =============================================================================
hr "③ 容器 $CN —— 浏览器实际会下载的那份"
if ! command -v docker >/dev/null 2>&1; then
  no "本机没有 docker 命令"
elif ! docker inspect "$CN" >/dev/null 2>&1; then
  no "容器 $CN 不存在（没起？）"
else
  inf "容器状态：$(docker inspect -f '{{.State.Status}}' "$CN")"
  inf "挂载映射："
  docker inspect -f '{{range .Mounts}}         {{.Source}}  ->  {{.Destination}}{{"\n"}}{{end}}' "$CN"
  inf "容器内 /usr/share/nginx/html/assets/："
  docker exec "$CN" ls -la /usr/share/nginx/html/assets/ 2>/dev/null | tail -n +2 | sed 's/^/         /'
  inf "容器内 index.html 引用的 js："
  docker exec "$CN" sh -c 'grep -o "assets/[^\"]*\.js" /usr/share/nginx/html/index.html' 2>/dev/null | sed 's/^/         /'
  hit=$(docker exec "$CN" sh -c "grep -rl '$MARK' /usr/share/nginx/html/assets/" 2>/dev/null || true)
  if [ -n "$hit" ]; then ok "容器内命中「$MARK」："; printf '%s\n' "$hit" | sed 's/^/         /'
  else no "容器内没有任何文件含「$MARK」—— 容器拿到的是旧代码"; fi
fi

# =============================================================================
hr "④ 挂载源 与 构建目录 是不是同一个"
MSRC=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/usr/share/nginx/html"}}{{.Source}}{{end}}{{end}}' "$CN" 2>/dev/null || true)
inf "容器挂载源：${MSRC:-<取不到>}"
inf "你构建处　：$DIST"
if [ -n "${MSRC:-}" ]; then
  R1=$(readlink -f "$MSRC" 2>/dev/null || printf '%s' "$MSRC")
  R2=$(readlink -f "$DIST" 2>/dev/null || printf '%s' "$DIST")
  if [ "$R1" = "$R2" ]; then ok "两者一致 —— 挂载没问题"
  else no "两者不一致！容器挂的根本不是你构建的目录，这就是根因"; fi
fi

# =============================================================================
hr "⑤ 走网关（浏览器实际走的路径）"
if ! command -v curl >/dev/null 2>&1; then
  no "本机没有 curl，跳过（不影响前面的结论）"
else
  URL="http://localhost:${GW_PORT}/design_ui/"
  inf "GET $URL"
  HTML=$(curl -s --max-time 10 "$URL" 2>/dev/null || true)
  if [ -z "$HTML" ]; then
    no "拿不到响应。网关没起？端口不对？用 GW_PORT=实际端口 重跑"
  else
    JS=$(printf '%s' "$HTML" | grep -o 'assets/[^"]*\.js' | head -1)
    inf "返回的 index.html 引用：${JS:-<没解析到>}"
    if [ -n "$JS" ]; then
      N=$(curl -s --max-time 20 "http://localhost:${GW_PORT}/design_ui/${JS}" 2>/dev/null | grep -c "$MARK" || true)
      if [ "${N:-0}" -gt 0 ]; then
        ok "该 js 含「$MARK」—— 服务器整条链路是新的，问题在浏览器缓存/标签页"
      else
        no "该 js 不含「$MARK」—— 服务器链路发出去的仍是旧代码"
      fi
    fi
  fi
fi

# =============================================================================
hr "判定"
cat <<EOF
  A) ① 无输出        → 源码没改对文件。两个工程有同名 AppHeader.tsx，注意是
                       design-ui-frontend/ 那一份，不是 frontend/ 那一份。

  B) ① 有、② 无      → 构建没带上改动。到 $UI 下重跑：
                         npm run build
                       注意它是 tsc -b && vite build —— TS 报错就 && 短路，
                       dist/ 一个字节都不会更新，错误打印在最前几行。

  C) ② 有、③ 无      → 容器挂的不是你构建的 dist。看 ④ 的比对结果，
                       改 $UI/docker-compose.yml 里 volumes 的挂载源，
                       然后：docker compose -f $UI/docker-compose.yml up -d --force-recreate ui-frontend

  D) ④ 不一致        → 同 C。

  E) ③ 有、⑤ 的 js 不含 → 网关/nginx 在发旧的 index.html：
                       docker compose -f $UI/docker-compose.yml restart

  F) ⑤ 的 js 含「$MARK」而页面依旧 → 服务器全是新的，纯浏览器侧：
                       先用无痕窗口打开 http://<服务器>:${GW_PORT}/design_ui/
                       如果无痕正常 → 是普通缓存，清一下即可。
                       如果无痕也一样 → 你打开的可能是主前端：/design_agent/space
                       的面包屑也会显示「| 个人空间」，看最左边 logo 能不能点，
                       能点就是主前端（新前端的 logo 是死的）。
EOF
