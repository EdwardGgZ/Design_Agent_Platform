from __future__ import annotations

from pathlib import Path

from app.config import settings
from app.db.models import SessionType

# 存量页面编辑的系统提示词。内容在技能目录里（与 design-taste-frontend 共用
# 同一 skill_dir），这里只负责读文件 + 拼标记，便于单独改文案而不动 Python。
PROMPT_MARKER = "prototype-edit:v1"
_TEMPLATE_PATH = Path("design-taste-frontend/references/edit.md")


def build_edit_mode_prompt(session_type: SessionType | str | None) -> str | None:
    """编辑会话的系统提示词；非编辑类型返回 None（不注入）。

    模板原样返回：优先级声明（本规范优先于 SKILL.md）写在 edit.md 里，
    不在这里重复一遍 —— 同一句话两处出现，改一处忘一处就会自相矛盾。
    与 generation_modes 的 builder 同构：读不到 / 为空 / 缺标记一律抛错，
    避免静默产出一个「看起来注入了、其实没生效」的会话。
    """
    value = getattr(session_type, "value", session_type)
    if value != SessionType.DESIGN_TASTE_FRONTEND_EDIT.value:
        return None

    path = Path(settings.skills_root) / _TEMPLATE_PATH
    template = path.read_text(encoding="utf-8").strip()
    if not template:
        raise ValueError(f"编辑规范模板为空：{path}")
    # 标记是 _merge_system_prompt 幂等合并的依据：标记丢了会导致重复注入。
    if PROMPT_MARKER not in template:
        raise ValueError(f"编辑规范缺少标记 {PROMPT_MARKER}：{path}")
    return template
