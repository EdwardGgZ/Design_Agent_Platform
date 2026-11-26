"""技能注册表 —— session_type 到技能名称/配置/归档器的统一映射入口。

两层职责:
  1. 运行时配置（SkillConfig）→ supervisor 创建会话时读取 skill_dir / extra_args 等
  2. 持久化策略（SkillArchiver）→ pool_agent / session_store 保存/恢复时按类型选择归档器

插件发现:
  app.plugins.<name> 下的每个子包如果暴露 register() 函数，
  会自动被发现并调用，将其注册到全局映射表。
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
from pathlib import Path

from app.config import settings
from app.plugins.base import SkillConfig, SkillInfo
from app.plugins.frontend.prompts import SYSTEM_PROMPT as DESIGN_TASTE_SYSTEM_PROMPT
from app.plugins.drawio.prompts import SYSTEM_PROMPT as DRAWIO_SYSTEM_PROMPT
from app.plugins.hyperframes.prompts import SYSTEM_PROMPT as HYPERFRAMES_SYSTEM_PROMPT

log = logging.getLogger(__name__)

# ── 全局注册表（模块加载时填充）────────────────────────────────────────

SKILL_REGISTRY: dict[str, SkillConfig] = {}
_SKILL_CATALOG: dict[str, SkillInfo] = {}
SKILL_ARCHIVER_MAP: dict[str, type] = {}
# plugin_name -> (router, tags) 映射，供 main.py 挂载路由
PLUGIN_REGISTRY: dict[str, tuple] = {}


# ── 插件发现与自动注册 ──────────────────────────────────────────────────


def _register_plugin(
    name: str,
    config: SkillConfig | None = None,
    info: SkillInfo | None = None,
    archiver: type | None = None,
    router: object | None = None,
    tags: list[str] | None = None,
) -> None:
    """向全局注册表注册一个插件。"""
    if config is not None:
        SKILL_REGISTRY[config.skill_name] = config
    if info is not None:
        _SKILL_CATALOG[info.type_name] = info
    if archiver is not None:
        SKILL_ARCHIVER_MAP[name] = archiver
    if router is not None:
        PLUGIN_REGISTRY[name] = (router, tags or [name])


def discover_plugins() -> None:
    """自动扫描 app.plugins 下的子包并调用其 register() 函数。"""
    import app.plugins as pkg

    pkg_path = Path(pkg.__file__).parent if pkg.__file__ else Path(__file__).parent

    for _, module_name, is_pkg in pkgutil.iter_modules([str(pkg_path)]):
        if not is_pkg or module_name.startswith("_"):
            continue
        try:
            mod = importlib.import_module(f"app.plugins.{module_name}")
            if hasattr(mod, "register"):
                mod.register(_register_plugin)
                log.info("已注册插件: %s", module_name)
            else:
                log.debug("插件 %s 未提供 register() 函数，跳过", module_name)
        except Exception:
            log.exception("加载插件 %s 失败", module_name)


# ── 手动注册内置插件 ────────────────────────────────────────────────────

def _register_builtins() -> None:
    """注册内置技能插件（配置 + 归档器 + 路由）。"""
    from app.plugins.frontend import FrontendArchiver
    from app.plugins.frontend.router import router as frontend_router
    from app.plugins.drawio import DrawioArchiver
    from app.plugins.drawio.router import router as drawio_router
    from app.plugins.hyperframes import HyperframesArchiver
    from app.plugins.hyperframes.router import router as hyperframes_router

    # ── 前端设计 ──
    _register_plugin(
        name="design-taste-frontend",
        config=SkillConfig(
            skill_dir="design-taste-frontend",
            skill_name="design-taste-frontend",
            display_name="UI 原型设计",
            description="基于设计品味的 UI 原型生成，支持 HTML/CSS/React 前端代码产出",
            default_permission_policy="full_auto",
            # 模型由前端选择（extra_oh_args 注入 --model）；平台不注入
            # OPENHARNESS_MODEL env（会压住容器内 /model 切换）。
            extra_args=[
                "--append-system-prompt",
                DESIGN_TASTE_SYSTEM_PROMPT,
            ],
            workspace_base_name="design-workspace",
            # 页面设计保留最近 10 轮产物
            retain_artifact_turns=10,
        ),
        info=SkillInfo(
            type_name="design-taste-frontend",
            display_name="页面设计",
            description="使用 AI 设计前端页面，输出 React/HTML 源码",
            icon="🎨",
        ),
        archiver=FrontendArchiver,
        router=frontend_router,
        tags=["前端设计"],
    )
    _register_plugin(
        name="design-taste-frontend-edit",
        config=SkillConfig(
            # skill_dir 复用生成专区的目录：技能内容完全相同，只是提示词与
            # 上传语义不同，没必要复制一份技能包（复制会导致两边漂移）。
            skill_dir="design-taste-frontend",
            # ⚠ skill_name 是 SKILL_REGISTRY 的键，而 get_skill_config() 用
            # session_type 去查 —— 必须写成新类型值。写成 "design-taste-frontend"
            # 会覆盖生成专区的条目，导致生成会话取到编辑配置。
            skill_name="design-taste-frontend-edit",
            display_name="存量页面编辑",
            description="上传现有页面（HTML / Vue / 截图），在既有结构上按需求改造",
            default_permission_policy="full_auto",
            extra_args=[
                "--append-system-prompt",
                DESIGN_TASTE_SYSTEM_PROMPT,
            ],
            # 与生成共用同一个模块层（design-workspace/{sid}）：工作区按会话 ID
            # 分层，不会互相踩；复用后 FrontendArchiver 冷恢复路径不变。
            workspace_base_name="design-workspace",
            retain_artifact_turns=10,
        ),
        info=SkillInfo(
            type_name="design-taste-frontend-edit",
            display_name="存量页面编辑",
            description="在已有页面上迭代改造，输出完整 HTML / Vue 文件",
            icon="✏️",
        ),
        archiver=FrontendArchiver,
        # router 故意不传：frontend_router 的 prefix 是 /ui，同一对象注册两次
        # 会让 main.py 重复 include_router，产生重复路由。该路由只有占位端点，
        # 会话创建走通用的 /v1/sessions。
        router=None,
        tags=["前端设计"],
    )
    _register_plugin(
        name="drawio-skill",
        config=SkillConfig(
            skill_dir="drawio-skill",
            skill_name="drawio-skill",
            display_name="架构图 / DrawIO 设计",
            description="生成 DrawIO 架构图、流程图、UML 图等可视化图表",
            default_permission_policy="full_auto",
            extra_args=[
                "--append-system-prompt",
                DRAWIO_SYSTEM_PROMPT,
            ],
            workspace_base_name="drawio-workspace",
            # 流程图设计保留最近 10 轮产物
            retain_artifact_turns=10,
        ),
        info=SkillInfo(
            type_name="drawio-skill",
            display_name="流程图设计",
            description="使用 AI 设计流程图，输出 .drawio / PNG / SVG",
            icon="📊",
        ),
        archiver=DrawioArchiver,
        router=drawio_router,
        tags=["DrawIO 设计"],
    )

    # ── 视频 ──
    _register_plugin(
        name="hyperframes",
        config=SkillConfig(
            skill_dir="hyperframes",
            skill_name="hyperframes",
            display_name="宣传视频生成",
            description="基于 HyperFrames 引擎生成宣传视频、动画等多媒体内容",
            default_permission_policy="full_auto",
            extra_args=[
                "--append-system-prompt",
                HYPERFRAMES_SYSTEM_PROMPT,
            ],
            workspace_base_name="video-workspace",
            # 视频渲染产物体积大，仅保留当前轮
            retain_artifact_turns=1,
        ),
        info=SkillInfo(
            type_name="hyperframes",
            display_name="宣传视频设计",
            description="使用 AI 设计宣传视频，输出视频工程及 MP4",
            icon="🎬",
        ),
        archiver=HyperframesArchiver,
        router=hyperframes_router,
        tags=["视频生成"],
    )


# 模块加载时自动注册内置插件
_register_builtins()

# 自动发现外部插件
discover_plugins()


# ── 查询函数 ────────────────────────────────────────────────────────────

# 所有会话运行时恒注入的通用技能（跨会话类型能力，如需求文档解析、本地图标库）
COMMON_SKILLS = ("read-document", "icons")


def resolve_skill_names(session_type: str) -> list[str]:
    """解析会话类型需要注入的技能目录名（通用技能恒在最前）。

    与 pool_agent._sync_skills 的按需分发语义一致：返回
    [COMMON_SKILLS...] + [skill_dir] + [depends_on...]（去重），供
    运行时经 backend 侧 put_archive 注入容器技能目录
    （见 app/pool/skills.py，warm_pool 激活前 / 容器 start 前注入）。
    """
    try:
        cfg = get_skill_config(session_type)
        skill_dirs = [cfg.skill_dir] + list(cfg.depends_on or [])
    except Exception:
        skill_dirs = []
    return list(COMMON_SKILLS) + [
        d for d in skill_dirs if d and d not in COMMON_SKILLS
    ]


def get_skill_config(session_type: str) -> SkillConfig:
    """根据会话类型获取技能运行时配置。

    Raises:
        ValueError: 会话类型未在注册表中注册。
    """
    config = SKILL_REGISTRY.get(session_type)
    if config is None:
        raise ValueError(f"未知的会话类型: {session_type}")
    return config


def list_skill_types() -> list[SkillInfo]:
    """列出所有可用技能类型（路由 /api/session-types 调用）。"""
    return list(_SKILL_CATALOG.values())


def get_skill_archiver(session_type: str):
    """根据 session_type 返回对应的归档器类。

    未识别的类型默认回退到 FrontendArchiver（全工程 tar.gz）。
    """
    from app.plugins.frontend import FrontendArchiver

    archiver = SKILL_ARCHIVER_MAP.get(session_type)
    if archiver is None:
        log.warning("未知 session_type=%s，回退到 FrontendArchiver", session_type)
        return FrontendArchiver
    return archiver


def resolve_skill_root(session_type: str) -> str | None:
    """根据 session_type 返回镜像内技能目录根路径。

    所有技能统一挂在 /skills 下，技能名即为子目录名。
    例如 "design-taste-frontend" → "/skills/design-taste-frontend"。
    """
    config = SKILL_REGISTRY.get(session_type)
    if config:
        return f"{settings.skills_root}/{config.skill_dir}"
    return None
