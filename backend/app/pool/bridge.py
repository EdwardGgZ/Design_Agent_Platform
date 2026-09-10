"""WS 桥接器 —— 将 supervisor 的 stdin/stdout 协议桥接到容器 pool_agent WebSocket。

实现 BackendRuntime 接口，supervisor 和 adapter 无需感知底层是
本地 oh 子进程还是远端容器。

生命周期::

    backend = WarmPoolBackend(slot=slot)
    await backend.start()              # WS 连接 → 容器 /ws
    await backend.write_line(...)      # → WS 发送
    line = await backend.stdout_lines.get()  # ← WS 接收
    await backend.shutdown()           # 关闭 WS + 归还槽位
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

import re

import aiohttp

from app.pool.manager import PoolSlot

logger = logging.getLogger(__name__)

# pool-agent 在 oh 退出时广播的诊断行，形如：
#   [pool-agent] oh 子进程已退出 (exit code=1)
_OH_EXIT_RE = re.compile(r"\[pool-agent\] oh 子进程已退出 \(exit code=(-?\d+)\)")


class WarmPoolBackend:
    """将 supervisor 的 stdin/stdout 协议桥接到容器 pool_agent 的 WebSocket。"""

    def __init__(self, *, slot: PoolSlot) -> None:
        self._slot = slot
        self._ws_url = slot.ws_url
        # 预暖池槽位索引：supervisor spawn 时登记到 LiveSession.warm_pool_index，
        # 使 teardown（process=None）之后仍能归还容器（H1 归还链修复）。
        self.warm_pool_index = slot.index
        self._ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self._session_local: Optional[aiohttp.ClientSession] = None
        self._read_task: Optional[asyncio.Task[None]] = None
        self.stdout_lines: asyncio.Queue[Optional[str]] = asyncio.Queue()
        self._exited = False
        self._shutting_down = False
        # pool-agent 广播的 oh 真实退出码（解析自
        # "[pool-agent] oh 子进程已退出 (exit code=X)" 诊断行）
        self._exit_code: Optional[int] = None

    @property
    def pid(self) -> int | None:
        """容器内 pid 对外无意义，返回 None。"""
        return None

    @property
    def shutting_down(self) -> bool:
        return self._shutting_down

    @property
    def exited(self) -> bool:
        return self._exited

    async def start(self) -> None:
        """建立到容器 pool_agent /ws 的 WebSocket 连接。"""
        self._session_local = aiohttp.ClientSession()
        try:
            self._ws = await self._session_local.ws_connect(self._ws_url)
        except BaseException:
            # 必须用 BaseException：客户端断开触发 teardown 会取消本任务，
            # CancelledError（BaseException 子类）不被 except Exception 捕获
            # —— session 漏关，被 GC 时报警告 "Unclosed client session"。
            await self._session_local.close()
            self._session_local = None
            raise
        self._read_task = asyncio.create_task(self._read_ws())

    async def write_line(self, payload: str) -> None:
        """通过容器 WS 桥接器发送一行到 oh stdin。

        桥接已关闭/发送失败时抛 ConnectionError —— 绝不静默丢弃：
        submit 被丢掉会让轮次泵一直等到 turn_timeout 才失败（用户侧
        表现为"卡住很久然后超时"）。抛错后由 stream_turn 立即终结轮次
        并把会话收敛为 COLD，重连即自动重建。
        """
        if not self._ws or self._ws.closed:
            raise ConnectionError("warm pool bridge closed — oh stdin unavailable")
        try:
            await self._ws.send_str(payload)
        except ConnectionError:
            raise
        except Exception as exc:
            raise ConnectionError(f"warm pool bridge send failed: {exc}") from exc

    async def wait(self, timeout: float | None = None) -> int:
        """等待远端 oh 进程退出（由容器编排），返回真实退出码。

        pool-agent 在 oh stdout EOF 时会广播诊断行
        ``[pool-agent] oh 子进程已退出 (exit code=X)``，_read_ws 解析后
        存入 ``self._exit_code``；读取任务结束（EOF 哨兵已入队）后返回它，
        返回真实退出码，避免后端误记 "exit=0" 而失去诊断价值。

        WS 关闭前未收到广播行（例如 oh 在 platform 连接注册前就快速
        退出，agent 侧无 WS 客户端可广播）时返回 -1 —— 明确表示
        「无法确认真实退出码」，而不是伪装成「正常退出(0)」。
        """
        if self._read_task:
            try:
                await asyncio.wait_for(
                    asyncio.shield(self._read_task), timeout=timeout
                )
            except asyncio.TimeoutError:
                pass
        return self._exit_code if self._exit_code is not None else -1

    async def shutdown(self, grace: float = 10.0) -> int:
        """关闭 WS 连接并归还预暖池槽位。

        try/finally 保证 ClientSession 无条件关闭：若 _ws.close() 或读取任务
        取消等待中途抛错 / 被取消，跳过 session close 会泄漏连接 —— GC 时
        报警告 "Unclosed client session"。shutdown 幂等（各步骤均有空值 /
        状态守卫），重复调用安全。
        """
        self._shutting_down = True
        try:
            if self._ws and not self._ws.closed:
                await self._ws.close()
        finally:
            if self._read_task and not self._read_task.done():
                self._read_task.cancel()
                try:
                    await self._read_task
                except asyncio.CancelledError:
                    pass
            if self._session_local:
                await self._session_local.close()
                self._session_local = None
        return 0

    async def kill_group(self) -> None:
        """强制终止（关闭 WS + 归还槽位）。"""
        await self.shutdown(grace=0)

    async def _read_ws(self) -> None:
        """从容器 WS 读取文本帧 → stdout_lines 队列。

        None 是 EOF 哨兵，通知 adapter 停止读取。
        """
        try:
            async for msg in self._ws:  # type: ignore[union-attr]
                if msg.type == aiohttp.WSMsgType.TEXT:
                    m = _OH_EXIT_RE.search(msg.data)
                    if m:
                        self._exit_code = int(m.group(1))
                    await self.stdout_lines.put(msg.data)
                elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    break
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("WarmPoolBackend 读取错误：%s", exc)
        finally:
            self._exited = True
            await self.stdout_lines.put(None)
