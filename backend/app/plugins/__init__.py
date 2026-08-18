"""插件系统 —— 每个功能模块独立管理自己的路由、Schema 和归档逻辑。

插件接口协议:
  - router: FastAPI APIRouter（可选，无端点时为 None）
  - archiver: 技能归档器类（可选）
  - config: SkillConfig 运行时配置（可选）
  - info: SkillInfo 前端展示元信息（可选）

所有插件通过 registry.py 自动发现和注册。
"""

from app.plugins.registry import (
    SkillConfig,
    SkillInfo,
    discover_plugins,
    get_skill_archiver,
    get_skill_config,
    list_skill_types,
    PLUGIN_REGISTRY,
    SKILL_ARCHIVER_MAP,
    SKILL_REGISTRY,
    _SKILL_CATALOG,
)

__all__ = [
    "SkillConfig",
    "SkillInfo",
    "discover_plugins",
    "get_skill_archiver",
    "get_skill_config",
    "list_skill_types",
    "PLUGIN_REGISTRY",
    "SKILL_ARCHIVER_MAP",
    "SKILL_REGISTRY",
    "_SKILL_CATALOG",
]
