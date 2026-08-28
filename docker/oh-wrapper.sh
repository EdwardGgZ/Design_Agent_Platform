#!/bin/bash
# ============================================================================
# oh / ohmo / openharness 统一包装脚本
# ============================================================================
# 功能:
#   1. 解析全部 --skill 参数（可多个），按需复制技能目录（实现技能隔离）
#   2. 若未指定 --skill，降级为全量复制（兼容调试场景）
#   3. 可选 node_modules 兜底（Dockerfile.fix 使用）
#   4. 透传参数给真正的 oh 二进制（--skill 为 wrapper 私有参数，透传前剔除）
#
# 技能依赖映射: 无——技能均只复制自身（design-taste-frontend /
# drawio-skill / hyperframes / read-document），不额外复制依赖技能。
# ============================================================================

# ── 1. 解析全部 --skill 参数并过滤透传 ──────────────────────────────────
# --skill 仅由 wrapper 消费（按需复制技能）；真二进制不接受（实测
# "No such option: --skill"），因此收集技能名后从透传参数中剔除。
SKILLS_TO_COPY=()
FILTERED_ARGS=()
prev=""
for arg in "$@"; do
    if [[ "$prev" == "--skill" ]]; then
        SKILLS_TO_COPY+=("$arg")
        prev=""
        continue
    fi
    if [[ "$arg" == "--skill" ]]; then
        prev="--skill"
        continue
    fi
    FILTERED_ARGS+=("$arg")
done

# ── 2. 按需同步技能到目标目录 ───────────────────────────────────────────
# 技能源 /skills 由宿主机 skills/ 只读挂载（唯一技能挂载点，热更新）。
sync_skills_to() {
    local target="$1"
    rm -rf "$target" 2>/dev/null
    mkdir -p "$target"

    if [[ ${#SKILLS_TO_COPY[@]} -gt 0 ]]; then
        for dir in "${SKILLS_TO_COPY[@]}"; do
            if [[ -d "/skills/$dir" ]]; then
                cp -a "/skills/$dir" "$target/$dir" 2>/dev/null || true
            fi
        done
    else
        # 无 --skill 时全量复制（兼容性降级）
        cp -a /skills/. "$target/" 2>/dev/null || true
    fi
}

sync_skills_to /root/.openharness/skills
sync_skills_to /app/skills
sync_skills_to /workspaces/skills

# ── 3. node_modules 兜底（仅 Dockerfile.fix 环境生效）───────────────────
# 当源码挂载遮蔽了镜像内置的 pip 包 _frontend/ 路径时，
# 将镜像预装的 node_modules 复制到挂载的 dev 路径下。
_FE_SRC=$(/opt/venv/bin/python -c "import site; print(site.getsitepackages()[0])" 2>/dev/null || echo "")
if [[ -n "$_FE_SRC" ]]; then
    _FE_SRC="$_FE_SRC/openharness/_frontend"
    if [[ -f /app/frontend/terminal/package.json ]] && \
       [[ -d "$_FE_SRC/node_modules" ]] && \
       [[ ! -f /app/frontend/terminal/node_modules/.bin/tsx ]]; then
        rm -rf /app/frontend/terminal/node_modules 2>/dev/null
        cp -a "$_FE_SRC/node_modules" /app/frontend/terminal/node_modules 2>/dev/null || true
    fi
fi

# ── 4. 透传给真正的二进制（--skill 已剔除）────────────────────────────
# BIN_NAME 由调用方通过环境变量注入（oh / ohmo / openharness）
exec "${REAL_BIN:-/opt/venv/bin/oh}" --permission-mode full_auto "${FILTERED_ARGS[@]}"
