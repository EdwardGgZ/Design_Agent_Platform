from __future__ import annotations

from pathlib import Path

from app.config import settings

GENERATION_MODES = ("default", "pc", "mobile")
MODE_LABELS = {
    "default": "默认生成",
    "pc": "行内 PC 端规范",
    "mobile": "行内移动端规范",
}
_TEMPLATE_PATHS = {
    "pc": Path("design-taste-frontend/references/generation-modes/pc.md"),
    "mobile": Path("design-taste-frontend/references/generation-modes/mobile.md"),
}


def build_generation_mode_prompt(mode: str) -> str | None:
    if mode not in GENERATION_MODES:
        raise ValueError(f"不支持的生成模式：{mode}")
    if mode == "default":
        return None

    path = Path(settings.skills_root) / _TEMPLATE_PATHS[mode]
    template = path.read_text(encoding="utf-8").strip()
    if not template:
        raise ValueError(f"生成规范模板为空：{path}")

    return (
        f"### 原型生成模式：{MODE_LABELS[mode]}（generation-mode:{mode}）\n"
        "以下规范优先于通用桌面布局偏好，后续生成与修改必须持续遵循。\n\n"
        f"{template}"
    )
