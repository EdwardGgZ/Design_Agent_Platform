"""单个活跃 / 冷却会话的内存状态，封装 BackendRuntime + 状态簿记。

从 supervisor 拆分出来独立成模块，避免各 mixin 模块因引用 LiveSession
类型而与 supervisor 形成循环依赖。本模块只依赖低层组件，不依赖
SessionSupervisor。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import Any

from app.core.adapter import ProtocolAdapter
from app.runtime.factory import BackendRuntime
from app.session.lifecycle import SessionState, is_live_process

log = logging.getLogger(__name__)


class LiveSession:
    """单个活跃 / 冷却会话的内存状态，封装 BackendRuntime + 状态簿记。"""

    def __init__(
        self,
        *,
        sid: uuid.UUID,
        login_name: str,
        cwd: Path,
        session_id: str,
        session_type: Any,  # SessionType
        permission_policy: str,
        extra_args: list[str],
        epoch: int,
    ) -> None:
        self.sid = sid
        self.login_name = login_name
        self.cwd = cwd
        self.session_id = session_id
        self.session_type = session_type
        self.permission_policy = permission_policy
        # 容器实际权限模式：池化容器启动时 settings.json 被写死 full_auto
        # （pool/agent.py _ensure_oh_settings）。会话策略（permission_policy）
        # 只是前端显示/DB 记录值，与容器实际模式可能不一致 —— 切换命令
        # 以本字段对比为准，否则会话策略一旦等于目标模式（default==default）
        # 就永不触发切换，容器一直 full_auto、审批弹窗永远不出现。
        self.container_permission_mode: str = "full_auto"
        self.extra_args = extra_args
        self.epoch = epoch
        self.state: SessionState = SessionState.CREATING
        self._turn_index: int = 0

        # 后端运行时：WarmPoolBackend（预暖池容器桥接，WS-C、D3）。
        self.process: BackendRuntime | None = None
        self.adapter: ProtocolAdapter | None = None
        # 容器就绪标志：收到 oh 的 ready 事件后置 True。就绪前不向 oh
        # 写入任何内容（submit_line），避免产生空 prompt 的 phantom turn。
        self.ready: bool = False

        # 单写入者：同一时间最多一个对话轮次。
        self._busy = False
        self._assistant_buf: list[str] = []
        self._turn_stdout: list[str] = []  # 无前缀的行，用于产物定位
        # 中断轮次保存点：本轮观察到的语义正确事件（平台侧快照，与 oh 内存
        # 消息解耦）。中断终态化时写入 ConversationTurn.recovered_context，
        # 供恢复会话时把上下文接回去（规避 oh 不落盘中断轮次导致的失忆）。
        self._turn_events: list[dict[str, Any]] = []
        # 本轮已累积事件的字符数（体积硬上界判定，见 recovery_context
        # .append_turn_event；每轮开始随 _turn_events 一并清零）。
        self._turn_event_chars: int = 0
        # 本轮已用掉的「模型异常自动催答」次数（上限见 settings
        # .empty_reply_retry_limit，涵盖空回复与同类「模型没吐字」的兜底异常）。
        # 放在 live 而非 stream_turn 局部：催答是多轮次事件泵循环里的重入，局部
        # 变量会被下一帧重置。每轮开始时随 _assistant_buf 一并清零。
        self._model_retry_nudges: int = 0
        # 当前活跃轮次 DB 行引用：interrupt 时据此把它定格为 INTERRUPTED
        # 并落库 recovered_context（stream_turn 创建 turn 后写入）。
        self._current_turn: "Any | None" = None
        # 用户主动中断意向（规划中）：interrupt() 在真正向 oh 下发 SIGINT
        # 之前置位，使并发跑的 stream_turn 事件泵能以 INTERRUPTED 终态化本轮
        # （而非被 line_complete/EOF 抢先标成 COMPLETED/FAILED），从而保证
        # recovered_context 写入、恢复会话时上下文能接回去。stream_turn 终态
        # 后由 _finalize_turn 清空。
        self._interrupting: bool = False
        # 中断上下文消费水位：已注入过续接上下文的中断轮次 turn_index（-1 表示
        # 尚未消费过任何中断）。语义是「**每个**中断轮次只接回一次」：注入后
        # 水位抬到该轮次，后续轮次不再注入；再次中断会产生更高的轮次索引，
        # 届时重新触发注入。
        # 不能用「是否已注入过」的布尔量 —— 那会让会话内第二次及以后的中断
        # 永远无法再接回上下文。
        self._recovery_consumed_turn: int = -1

        # ── oh 行状态（一次 submit_line 对应一条 line_complete）──────────
        # 平台与 oh 之间没有行 ID，只能用「有没有 pending 行」+「行序号」做
        # 最小归属：每次提交前等待上一条行收尾，避免旧行的 line_complete 被
        # 当前轮次消费（空回复催答残留事件的根因）。
        self._line_pending: bool = False
        self._line_kind: str | None = None
        self._line_seq: int = 0
        self._line_started_at: float = 0.0
        # 无 pending 行时仍收到 line_complete 的次数（重复/陈旧哨兵观测）。
        self._stale_line_completes: int = 0
        # 当前轮次的消费任务：teardown 前 cancel/await，避免 adapter 置空后
        # 事件泵继续解引用 live.adapter.events。
        self._turn_task: asyncio.Task[None] | None = None
        # teardown 进行中：事件泵看到后按 INTERRUPTED 干净退出，不再走
        # crash 收尾（否则会与拆除路径双重 finalize）。
        self._tearing_down: bool = False
        # 本轮终态化互斥/幂等：防止 teardown、GeneratorExit、错误分支并发
        # 对同一 turn 调 _finalize_turn，导致 _turn_index 多加一次。
        self._turn_finalizing: bool = False
        self._turn_finalized: bool = False

        # 交互式审批：request_id → 等待客户端回复的 future。
        self._pending_approvals: dict[str, asyncio.Future[dict[str, Any]]] = {}
        # 待审批自动拒绝超时任务：保持引用防止中途被 GC
        self._approval_timeout_tasks: dict[str, asyncio.Task[None]] = {}

        # WS 连接跟踪（用于空闲驱逐）
        self.ws_connections: set[Any] = set()
        self.idle_since: float | None = None  # 进入 IDLE 的 monotonic 时间（无 WS）
        # 断连后台运行：最后一个 WS 断开、宽限期到点仍 busy 时，置为进入后台的
        # monotonic 时间；attach_ws 清零。_detached_task 为可选的整体上限
        # watchdog（detached_turn_max_seconds > 0 时才创建）。
        self.detached_since: float | None = None
        self._detached_task: asyncio.Task[None] | None = None
        # 「页面仍打开但无真实交互」驱逐：last_activity 为最近一次真实活跃的
        # monotonic 时间（提交 / 审批 / turn 输出；WS 心跳不算），由
        # _no_activity_watch 巡检，超时驱逐（supervisor._evict_idle_ws）。
        self.last_activity: float = 0.0
        self._no_activity_task: asyncio.Task[None] | None = None
        # 驱逐重入守卫：驱逐体第一个 await 前设置，try/finally 中清除
        self.evicting: bool = False
        self._idle_task: asyncio.Task[None] | None = None
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._log_task: asyncio.Task[None] | None = None

        # 预暖池：所属预暖容器池中的槽位索引。
        self.warm_pool_index: int | None = None

        # 中断后的进程重建标记：被中断的 oh 进程运行时内存含未闭合的
        # assistant tool_calls（工具结果因中断未回写）。直接复用该进程
        # 继续对话会把不完整历史发给 LLM API → 400。下次提交前据此
        # 杀掉进程并 --resume 从磁盘快照重启，丢弃运行时内存脏状态。
        self._interrupt_reset_pending: bool = False
        # 轮内「中断后进程重建」连续失败计数（stream_turn._interrupt_reset_pending
        # 分支）：重建成功清零、失败自增；达 settings.resume_failure_limit 即短路
        # 不再重试并引导开新会话。仅在 live 存活期累积，会话被驱逐/重建后自然归零。
        self._resume_failures: int = 0

    @property
    def busy(self) -> bool:
        return self._busy

    def is_live(self) -> bool:
        return self.process is not None and is_live_process(self.state)
