"""插件接口协议 —— 定义每个功能模块需实现的标准接口。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


# ── 数据模型 ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class SkillInfo:
    """技能前端展示元信息（路由 /api/session-types 返回）。"""

    type_name: str  # "design-taste-frontend" 等
    display_name: str  # "页面设计" 等
    description: str  # 简要说明
    icon: str = "🎨"


@dataclass(frozen=True, slots=True)
class SkillConfig:
    """单个技能的 OpenHarness 运行时配置（supervisor spawn 时读取）。"""

    # 技能在 skills/ 下的子目录名
    skill_dir: str
    # 技能在 OpenHarness 中的注册名（与 skills.yaml 中 name 对应）
    skill_name: str
    # 前端展示名称
    display_name: str
    # 技能描述
    description: str
    # 默认权限策略
    default_permission_policy: str = "full_auto"
    # 传递给 oh 的额外参数（如 --skill, --skill-dir）
    extra_args: list[str] = field(default_factory=list)
    # 工作空间基础路径（模块隔离：工作区目录与 MinIO key 均以模块分层）
    workspace_base_name: str = "workspace"
    # 产物轮次保留数：保留最近 N 轮的 TurnArtifact（html 默认 10，视频 2）
    retain_artifact_turns: int = 10
    # 依赖的其他技能目录
    depends_on: list[str] = field(default_factory=list)


# ── 插件协议 ────────────────────────────────────────────────────────────


class ArchiverProtocol(Protocol):
    """技能归档器接口协议。

    每个技能必须提供:
      - ARCHIVE_NAME: str  归档文件名
      - collect_files(workspace_dir, skip_patterns) -> list[(Path, str)]
      - create_archive(files) -> BytesIO
      - extract_archive(data, workspace_dir) -> None
    """

    ARCHIVE_NAME: str

    @classmethod
    def collect_files(
        cls, workspace_dir: Path, skip_patterns: set[str]
    ) -> list[tuple[Path, str]]: ...

    @classmethod
    def create_archive(
        cls, files: list[tuple[Path, str]]
    ) -> Any: ...  # BytesIO

    @classmethod
    def extract_archive(cls, data: bytes, workspace_dir: Path) -> None: ...
