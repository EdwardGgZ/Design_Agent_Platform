#!/bin/bash
# ============================================================================
# oh / ohmo / openharness 统一包装脚本
# ============================================================================
# 功能:
#   1. 解析 --skill 参数，按需复制技能目录（实现技能隔离）
#   2. 若未指定 --skill，降级为全量复制（兼容调试场景）
#   3. 可选 node_modules 兜底（Dockerfile.fix 使用）
#   4. 透传所有参数给真正的 oh 二进制
#
# 技能依赖映射（仅 hyperframes 依赖 pptx-to-html）:
#   - design-taste-frontend → 仅自身
#   - drawio-skill           → 仅自身
#   - hyperframes            → 自身 + pptx-to-html
# ============================================================================

# ── 1. 解析 --skill 参数 ──────────────────────────────────────────────────
SKILL=""
prev=""
for arg in "$@"; do
    if [[ "$prev" == "--skill" ]]; then
        SKILL="$arg"
        break
    fi
    prev="$arg"
done

# ── 2. 依赖解析 ───────────────────────────────────────────────────────────
# 格式: "skill_dir1 skill_dir2 ..."（空格分隔）
declare -A SKILL_DEPS=(
    ["hyperframes"]="pptx-to-html"
)

SKILLS_TO_COPY=()
if [[ -n "$SKILL" ]]; then
    SKILLS_TO_COPY+=("$SKILL")
    IFS=' ' read -ra DEPS <<< "${SKILL_DEPS[$SKILL]:-}"
    for dep in "${DEPS[@]}"; do
        if [[ -n "$dep" ]]; then
            SKILLS_TO_COPY+=("$dep")
        fi
    done
fi

# ── 3. 按需同步技能到目标目录 ───────────────────────────────────────────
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

# ── 4. node_modules 兜底（仅 Dockerfile.fix 环境生效）───────────────────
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

# ── 5. 透传给真正的二进制 ────────────────────────────────────────────────
# BIN_NAME 由调用方通过环境变量注入（oh / ohmo / openharness）
exec "${REAL_BIN:-/opt/venv/bin/oh}" --permission-mode full_auto "$@"
