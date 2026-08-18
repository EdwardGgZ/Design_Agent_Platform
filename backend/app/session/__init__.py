"""会话编排层 —— 生命周期管理 + 多节点路由 + 日志流。

旧模块维护说明：
  以下子模块已迁移到新架构，保留此文件作为向后兼容重导出:
    协议/适配器/产物/凭证 → app.core
    运行时（进程/容器/工厂）→ app.runtime
    预暖池（管理器/准入/代理/桥接）→ app.pool
    持久化（会话/租户/工作空间）→ app.store
    技能（注册/前端/流程图/视频）→ app.plugins

  新代码应直接导入新模块，旧导入路径暂不破坏。
"""

# ── 核心协议与适配（重导出自 app.core）─────────────────────────────
from app.core.protocol import (  # noqa: F401
    OHJSON_PREFIX, BackendEvent, FrontendRequest,
    EVENT_TO_FRAME, frame_type_for,
)
from app.core.adapter import ProtocolAdapter  # noqa: F401
from app.core.artifacts import (  # noqa: F401
    OutputNotFoundError, VideoMeta,
    locate_output_file, probe_mp4, probe_mp4_async,
)
from app.core.credentials import resolve_provider_credential  # noqa: F401

# ── 运行时（重导出自 app.runtime）─────────────────────────────────
from app.runtime.factory import BackendRuntime, make_backend  # noqa: F401
from app.runtime.process import (  # noqa: F401
    OhBackendProcess, BackendProcessError,
    BACKEND_START_FAILED_CODE, derive_session_id,
)
from app.runtime.container import OhBackendContainer, reclaim_orphan_containers  # noqa: F401

# ── 预暖池（重导出自 app.pool）────────────────────────────────────
from app.pool.manager import WarmPool, PoolSlot, PoolSlotState, get_warm_pool  # noqa: F401
from app.pool.bridge import WarmPoolBackend  # noqa: F401
from app.pool.admission import (  # noqa: F401
    ContainerPool, CapacityFullError, PoolAdmissionError,
    LoginQuotaExceeded, QueueFullError, QueueTimeoutError,
)
from app.pool.agent import _save_to_minio as _pool_save_to_minio  # noqa: F401

# ── 持久化（重导出自 app.store）───────────────────────────────────
from app.store.session import SessionStore, SessionArchiveMeta  # noqa: F401

# ── 技能（重导出自 app.plugins）────────────────────────────────────
from app.plugins.registry import (  # noqa: F401
    SkillInfo, get_skill_archiver, list_skill_types, SKILL_ARCHIVER_MAP,
    resolve_skill_root,
)

# ── 本模块原生产品 ────────────────────────────────────────────────
from app.session.supervisor import SessionSupervisor, LiveSession  # noqa: F401
from app.session.lifecycle import SessionState  # noqa: F401
from app.session.recovery import (  # noqa: F401
    ResumeDecision, RecoveryFailedError, RECOVERY_FAILED_CODE,
    resolve_for_conversation,
)
