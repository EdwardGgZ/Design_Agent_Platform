"""/v1/sessions/{sid}/ws WebSocket 端点。

单个长连接，处理 oh ``--backend-only`` 的实时双向流：
- ``{ type: "submit", text: "..." }`` → ``oh stdin``
- ``{ type: "approve", request_id: "...", allowed: true }`` → ``oh stdin``
- ``{ type: "retry" }`` → WS 关闭 → 客户端重新协商
- 服务器端帧: ``log`` / ``turn_start`` / ``turn_complete`` / ``heartbeat`` /
  ``turn_error`` / ``approval_request`` / ``backend_start_failed``

若会话在其他节点上存活，则代理到该节点（多节点代理）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import websockets
import websockets.exceptions
from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.document_parser import (
    build_attachment_context,
    edit_source_error,
    is_edit_session,
)
from app.db import SessionLocal, get_db
from app.db.models import Conversation, SessionStatus
from app.observability import metrics as obs_metrics
from app.observability.metrics import (
    POOL_BACKENDS_LIVE,
    POOL_QUEUE_DEPTH,
    POOL_QUEUE_WAIT,
    SESSION_BACKEND_FAILURES,
)
from app.pool.admission import (
    PoolAdmissionError,
    QueueFullError,
    QueueTimeoutError,
    LoginQuotaExceeded,
)
from app.pool.requirement_docs import (
    reconcile_requirement_docs,
    resolve_req_dir,
    resolve_req_dir_with_heal,
)
from app.session import logs as log_stream
from app.session.supervisor import CapacityFullError, SessionNotFound, get_supervisor
from app.session.lifecycle import SessionState
from app.runtime.factory import BackendProcessError, BACKEND_START_FAILED_CODE
from app.session.recovery import RecoveryFailedError, RECOVERY_FAILED_CODE
from app.observability import metrics as obs_metrics

router = APIRouter(tags=["websocket"])

log = logging.getLogger(__name__)

# 多节点路由：本地没有该会话 → 向持有节点发起内部 WS。

# ── 后端启动失败帮助函数 ─────────────────────────────────────────────────


def _emit_backend_failed(ws: WebSocket, code: str, message: str) -> None:
    """向 WS 客户端发送后端失败帧并递增计数器。"""
    SESSION_BACKEND_FAILURES.labels(code=code).inc()
    # 无效 ws 状态：supervisor 已将会话降级为 COLD/FAILED，断开客户端连接即可。
    # 此处不调用 raise/send_json —— 调用方负责优雅的 WS 关闭。


# ── WebSocket 控制器 ─────────────────────────────────────────────────────


async def _send_json(ws: WebSocket, payload: dict) -> bool:
    """安全发送 JSON 到 WebSocket，捕获客户端断开异常。

    返回是否发送成功 —— 调用方可据此累计失败次数，在半开连接
    （客户端已消失但 TCP 未断）时主动退出循环释放连接。
    """
    try:
        await ws.send_json(payload)
        return True
    except WebSocketDisconnect:
        raise
    except RuntimeError:
        # Starlette 内部的 WebSocket 状态无效 —— 客户端已离开。
        return False


async def _broadcast_frame(live: Any, payload: dict) -> None:
    """把 turn 流帧广播给会话所有存活 WS 连接（断线重连兜底）。

    若 turn 流帧只发往提交 submit 的那个连接，则该连接在 turn 执行中
    断开时，重连连接收不到任何后续帧（delta / tool / turn_complete），
    前端 turnActive 卡死、预览不出现 —— 表现为“页面生成完了但一直
    显示‘请等待完成’、消息只有一半”。广播保证只要连接在会话存活集合中
    就能收到终态帧；单连接发送失败（已断开未 detach）跳过，不影响
    其他连接。
    """
    if live is None:
        return
    for conn in list(getattr(live, "ws_connections", ())):
        try:
            await _send_json(conn, payload)
        except (WebSocketDisconnect, websockets.exceptions.ConnectionClosedOK):
            continue
        except RuntimeError:
            continue
        except Exception:
            log.exception("广播帧失败 (sid=%s)", getattr(live, "sid", "?"))


# 轮次流式转发 task 集合（fire-and-forget：保留引用防止被 GC，done 时移除）
_turn_tasks: set[asyncio.Task] = set()


async def _run_turn_stream(
    sup: Any,
    sid: Any,
    text: str,
    permission_mode: str | None,
    user_prompt: str | None = None,
    images: list[str] | None = None,
) -> None:
    """独立 task 入口：自建 DB 会话，再委派给 ``_consume_turn``。

    必须自建 session，不能复用 WS 请求作用域那个 ``db``：``get_db`` 的
    ``async with SessionLocal()`` 随 WS 请求 teardown 关闭，而本 task 是
    fire-and-forget（``asyncio.create_task``，全程不被 cancel）—— 客户端断线
    后它仍要继续跑完收尾。继续使用已关闭的 session 会让 ``_finalize_turn``
    落库抛异常并被 best-effort 吞掉 → 该轮 RUNNING 行永久残留（历史永远
    显示「执行中」，轮次过程明细也丢失）。
    """
    async with SessionLocal() as db:
        await _consume_turn(sup, sid, text, permission_mode, db, user_prompt=user_prompt, images=images)


async def _consume_turn(
    sup: Any,
    sid: Any,
    text: str,
    permission_mode: str | None,
    db: AsyncSession,
    user_prompt: str | None = None,
    images: list[str] | None = None,
) -> None:
    """消费 stream_turn 流式帧并广播给会话所有存活连接。

    与 WS 入站消息循环并发执行 —— 轮次执行期间（含 agent 发起审批、
    _await_approval 挂起等待用户回复的 modal_request 期）主循环仍能读取
    并处理客户端帧（approve/retry/ping）。否则审批回复帧堆在 socket
    缓冲无人读取，300s 后后端自动超时拒绝（approval request timed out;
    treated as rejected），用户点击“允许/拒绝”永远无效。

    user_prompt 为平台注入前的原始用户文本（落库用，text 是注入需求文档
    后的提交内容）；None 时回退 text（无注入的普通轮次）。
    """
    try:
        try:
            live = sup.get(sid)
        except SessionNotFound:
            live = None
        async for frame in sup.stream_turn(
            sid, text, db=db, permission_mode=permission_mode, user_prompt=user_prompt, images=images,
        ):
            if frame.get("type") == "turn_error":
                error_msg = frame.get("message", "对话轮次错误")
                SESSION_BACKEND_FAILURES.labels(code="turn_error").inc()
                # 崩溃前已登记的产物随帧透传，前端实时标记预览。
                # 广播到所有存活连接：提交连接断线后重连连接
                # 也能收到终态（否则前端 busy 卡死）。
                await _broadcast_frame(
                    live,
                    {
                        "type": "turn_error",
                        "message": error_msg,
                        "turn_index": frame.get("turn_index"),
                        "has_artifact": frame.get("has_artifact", False),
                    },
                )
            else:
                await _broadcast_frame(live, frame)

            if frame.get("type") in ("turn_complete", "turn_error"):
                # ── 本轮次结束（_finalize_turn 已持久化并释放 busy）────
                break
    except BackendProcessError as exc:
        # 后端进程崩溃：记录指标并广播终态帧（前端据此结束本轮）
        SESSION_BACKEND_FAILURES.labels(code="backend_crash").inc()
        log.warning("turn backend crash (sid=%s): %s", sid, exc)
        try:
            live = sup.get(sid)
        except SessionNotFound:
            live = None
        await _broadcast_frame(
            live,
            {"type": "turn_error", "message": str(exc)},
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.exception("对话轮次流式传输异常 (%s)", sid)
        await log_stream.log_event(
            str(sid), "error", f"[ws] _consume_turn unexpected error: {exc}"
        )
        try:
            live = sup.get(sid)
        except SessionNotFound:
            live = None
        await _broadcast_frame(
            live,
            {"type": "turn_error", "message": "对话轮次发生异常，请稍后重试"},
        )

    # ── COLD 收敛后释放连接（恢复改由用户下一次提交触发）──
    # 会话进程已拆除（state 转 COLD）时，旧连接继续挂着只会在已拆除的 adapter 上
    # 反复失败（用户提交永远收不到回答）。故在终态帧广播之后通知并关闭连接；
    # 关闭码取 4001：前端冻结自动重连、提交消息时才 wake() 唤醒 → 后端重注水。
    # 不能用 3001 —— 那会立刻触发前端自动 resume 重连，静默抢占该登录的并发槽位
    # 并注水数十秒；用户此时若正在切走 / 新建会话就会撞并发准入（误报超并发）。
    try:
        if live is not None and not live.is_live():
            await sup.close_ws_for_recovery(sid)
    except Exception:  # noqa: BLE001 — 收尾失败不应影响轮次终态
        log.warning("会话 COLD 后释放连接失败 (sid=%s)", sid)


async def _reconnect_deadline_callback(ws: WebSocket, live) -> None:
    """重连截止倒计时回调（SS-11）：重连窗口到期 → 关闭 WS。

    ``live.set_reconnect_timeout(deadline)`` 通过设置后台 timer callback
    来关闭 WS 连接，从而在重连窗口到期后断开客户端。
    """
    await asyncio.sleep(settings.session_dead_seconds)
    try:
        await ws.close(code=1001, reason="重连截止已过")
    except Exception:
        pass


@router.websocket("/{sid}/ws")
async def session_ws(
    ws: WebSocket,
    sid: uuid.UUID,
    resume: bool = Query(False),
    # GUIP 用户身份（WS 查询参数，内网环境真实值，dev 时从 URL ?User=xxx 读取）。
    # 浏览器 WebSocket API 不支持自定义头部，所以走 query param。
    # 与 REST 一致，login_name 由前端统一获取并强制非空（缺失/空 → 422）。
    user_login: str = Query(min_length=1),
    db: AsyncSession = Depends(get_db),
):
    """每个会话保持一条长连接 WebSocket。

    语义：
    - ``resume=false``：全新创建的会话（POST /sessions 后启动）。
    - ``resume=true``：重连现有会话（再水化或热重连）。

    流程：
    1. 认证 → 租户隔离。
    2. 本地存活 → 直接桥接。
    3. 本地不存在 → 多节点代理（若启用），否则拒绝。
    4. COLD 状态 → 尝试再水化恢复（resume=true）或拒绝。
    5. 桥接 oh 输出 → WS 客户端。
    """
    try:
        await ws.accept()
    except RuntimeError as exc:
        log.warning("WS accept 失败 (%s): %s", sid, exc)
        return

    sup = get_supervisor()

    # ── 本地无此会话 → 尝试恢复或拒绝 ─────────────────────────────
    if not sup.has(sid):
        if resume:
            conv = await db.get(Conversation, sid)
            if conv is None or conv.login_name != user_login:
                await ws.send_json({"type": "error", "message": "会话未找到"})
                await ws.close(code=3001)
                return
            if conv.status != SessionStatus.COLD:
                await ws.send_json({"type": "error", "message": "会话未处于可恢复状态"})
                await ws.close(code=3001)
                return
            # 恢复失败时自动重试（带间隔），向客户端暴露专用错误码。
            # 注意：RecoveryFailedError / RECOVERY_FAILED_CODE 已在模块顶部导入，
            # 不可在函数内重复 import —— 否则整个函数作用域内该名字被判定为局部
            # 变量，而本分支（sup.has(sid) 为真）会跳过这里的 import，下方 re-arm
            # 分支的 except RecoveryFailedError 将抛 UnboundLocalError 导致 WS 崩溃。
            recovery_attempt = 0
            max_recovery_attempts = settings.recovery_max_retries

            last_recovery_error = None
            while recovery_attempt < max_recovery_attempts:
                try:
                    await sup.create_session_from_existing(conv, user_login, db=db)
                    break
                except RecoveryFailedError as exc:
                    last_recovery_error = exc
                    recovery_attempt += 1
                    await asyncio.sleep(settings.recovery_retry_delay_seconds)
                except BackendProcessError as exc:
                    # 恢复启动失败路径（含启动被 teardown 打断）：supervisor
                    # 已 pop 该 live 并释放槽位、DB 收敛为 COLD 可重试 ——
                    # 优雅关闭并下发错误帧，而非让异常冒泡成 ASGI 500。
                    _emit_backend_failed(ws, "backend_crash", f"会话恢复失败: {exc}")
                    await ws.close(code=3001)
                    return
                except LoginQuotaExceeded as exc:
                    # 用户并发配额超限（如多标签页同时 resume）：不重试，
                    # 优雅关闭（supervisor 已收敛该 live 并释放槽位）。
                    await ws.send_json(
                        {
                            "type": "error",
                            "message": f"并发会话配额超限，请先关闭其他会话: {exc}",
                            "code": "QUOTA_EXCEEDED",
                        }
                    )
                    await ws.close(code=3001)
                    return
                except (CapacityFullError, QueueFullError, QueueTimeoutError) as exc:
                    # 节点容量满 / 排队超时（如切换会话时旧容器尚未释放）：
                    # 不自动重试 —— 前端收到 error 帧后只提示一次、不再自动
                    # 重连（否则每次重连都会再次撞击准入并反复弹窗）。
                    await ws.send_json(
                        {
                            "type": "error",
                            "message": f"服务容量已满，请稍后重试: {exc}",
                            "code": "CAPACITY_FULL",
                        }
                    )
                    await ws.close(code=3001)
                    return
            if last_recovery_error is not None and recovery_attempt >= max_recovery_attempts:
                _emit_backend_failed(
                    ws,
                    RECOVERY_FAILED_CODE,
                    f"重试 {max_recovery_attempts} 次后恢复失败: {last_recovery_error}",
                )
                await ws.close(code=3001)
                return
            # 重连成功：live 已注册到 supervisor，下方 sup.get(sid) 可取回。
        else:
            # resume=false → COLD 会话：前端应先调用 /activate
            conv = await db.get(Conversation, sid)
            if conv and conv.status == SessionStatus.COLD:
                await ws.send_json(
                    {
                        "type": "error",
                        # 不把内部接口路径（POST /v1/sessions/{sid}/activate）
                        # 报给用户：前端拿到 code=SESSION_COLD 本来就会自动唤醒，
                        # 文案与前端 SESSION_COLD 提示保持一致。
                        "message": "会话已冷却，正在自动唤醒（从快照重建容器，可能需要数十秒）…",
                        "code": "SESSION_COLD",
                    }
                )
                await ws.close(code=3001)
                return
            await ws.send_json({"type": "error", "message": "会话未找到"})
            await ws.close(code=3001)
            return

    # ── 用户归属校验（参考 ppt_agent 用户区分）────────────────────
    # 仅当 WS 客户端携带的 user_login 与会话所有者一致时才允许桥接；
    # resume 分支已在上方校验，此处覆盖本地存活（LIVE）会话的直接连接。
    try:
        live = sup.get(sid)
    except SessionNotFound:
        # has(sid) 与 get(sid) 之间的竞态：会话被并发驱逐/移除（如另一个
        # 连接触发 re-arm 失败收敛、空闲驱逐）。优雅关闭而非 ASGI 500。
        await ws.send_json({"type": "error", "message": "会话已释放，请刷新重试"})
        await ws.close(code=3001)
        return
    if live.login_name != user_login:
        await ws.send_json({"type": "error", "message": "无权访问该会话"})
        await ws.close(code=3003)
        return

    # ── COLD live 会话重连（停用/容量驱逐后进程已拆除、adapter 为空）──
    # 直接桥接会得到死连接（submit 时 stream_turn 抛 SessionNotFound）；
    # 与「本地无会话 + resume」分支一致，用 DB 行重新武装（re-arm）。
    if resume and live.state == SessionState.COLD:
        conv = await db.get(Conversation, sid)
        if conv is None:
            await ws.send_json({"type": "error", "message": "会话未找到"})
            await ws.close(code=3001)
            return
        try:
            await sup.create_session_from_existing(conv, user_login, db=db)
        except RecoveryFailedError as exc:
            _emit_backend_failed(
                ws, RECOVERY_FAILED_CODE, f"恢复失败: {exc}"
            )
            await ws.close(code=3001)
            return
        except BackendProcessError as exc:
            # re-arm 失败路径：supervisor 已 pop 该 live（池槽位已释放、
            # DB 收敛为 COLD 可重试），此处 get 必失败 —— 优雅关闭而非
            # 让 SessionNotFound 冒泡成 ASGI 500。
            _emit_backend_failed(ws, "backend_crash", f"会话恢复失败: {exc}")
            await ws.close(code=3001)
            return
        except LoginQuotaExceeded as exc:
            await ws.send_json(
                {
                    "type": "error",
                    "message": f"并发会话配额超限，请先关闭其他会话: {exc}",
                    "code": "QUOTA_EXCEEDED",
                }
            )
            await ws.close(code=3001)
            return
        except (CapacityFullError, QueueFullError, QueueTimeoutError) as exc:
            # 与 resume 分支一致：容量满/排队超时不下发错误帧则前端会收到
            # 1006 异常关闭 → 走指数退避自动重连，反复撞击准入弹窗。
            await ws.send_json(
                {
                    "type": "error",
                    "message": f"服务容量已满，请稍后重试: {exc}",
                    "code": "CAPACITY_FULL",
                }
            )
            await ws.close(code=3001)
            return
        try:
            live = sup.get(sid)
        except SessionNotFound:
            await ws.send_json({"type": "error", "message": "会话恢复失败，请刷新重试"})
            await ws.close(code=3001)
            return

    # ── 连接生命周期登记（空闲驱逐 / idle_since 依赖此钩子）─────────
    # attach 使会话进入 HOT 并取消空闲计时；连接退出时 detach 归位，
    # 无连接且过宽限期后 supervisor 会自动驱逐该会话释放槽位。
    sup.attach_ws(sid, ws)

    def _detach() -> None:
        try:
            sup.detach_ws(sid, ws)
        except Exception:
            pass

    # ── 重连截止倒计时（SS-11）───────────────────────────────────────
    deadline_task = None
    try:
        if resume and settings.session_dead_seconds > 0:
            if deadline_task is None and not live.busy:
                deadline_task = asyncio.create_task(
                    _reconnect_deadline_callback(ws, live)
                )
        # ── busy 模式下不允许并发分支 ──────────────────────────────────
        try:
            # 就绪泵（非空文本 turn）：等待容器 ready 并把 session_ready 帧
            # 转发给客户端；不产生空 prompt 的 phantom turn（RUNNING 卡死根因）。
            async for frame in sup.pump_ready(sid):
                try:
                    if frame.get("type") == "turn_error":
                        error_msg = frame.get("message", "对话轮次错误")
                        # 崩溃前已登记的产物随帧透传，前端实时标记预览。
                        await ws.send_json({
                            "type": "turn_error",
                            "message": error_msg,
                            "turn_index": frame.get("turn_index"),
                            "has_artifact": frame.get("has_artifact", False),
                        })
                    else:
                        await _send_json(ws, frame)
                except (WebSocketDisconnect, websockets.exceptions.ConnectionClosedOK):
                    # 客户端断开：停止发送但继续消费到终态帧，让后端完成
                    # 收尾（_finalize_turn 持久化 + 释放 busy）——否则轮次
                    # 永远卡 RUNNING、busy 卡 True（“请等待完成”死锁）。
                    pass

                if frame.get("type") in ("turn_complete", "turn_error"):
                    break
        finally:
            # 会话已就绪（pump_ready 走到 live.ready）后「重连截止」失去意义，
            # 取消之；若容器仍在 spawn（pump_ready 在 adapter 未挂/未 ready 时
            # 直接返回、不产出任何帧）则**保留**计时钟 —— 否则 finally 会立刻
            # 取消它，session_dead_seconds 重连窗口形同虚设，重度降级会话卡死
            # 的重连永远等不到服务端断开。
            if deadline_task and not deadline_task.done() and live.ready:
                deadline_task.cancel()
    except Exception:
        log.exception("WS 桥接异常 (%s)", sid)
        _detach()
        try:
            await ws.close(code=1011)
        except RuntimeError:
            # 客户端已断开/连接已关闭：二次 close 会抛 RuntimeError，忽略。
            pass
        return

    # ── 双向事件循环（持续接收入站 WS 消息）─────────────────────
    heartbeat_misses = 0
    try:
        while True:
            alive = sup.has(sid)
            if not alive:
                # 4403 SESSION_CLOSED（终态）：前端 handleClose 据此停止自动重连。
                # 必须用已注册的语义码 —— 1001 在前端无对应分支，会落入
                # default → scheduleReconnect，而对端每次 onopen 都清零
                # reconnectAttempt，对已关闭会话形成无限重连。
                await ws.close(code=4403, reason="会话已关闭")
                return
            try:
                raw = await asyncio.wait_for(ws.receive_text(), timeout=30)
                heartbeat_misses = 0
            except asyncio.TimeoutError:
                # 半开连接检测：心跳连续发送失败（客户端已消失但 TCP
                # 未断开）达到阈值后退出循环，释放连接与任务。
                if not await _send_json(ws, {"type": "heartbeat", "ts": time.time()}):
                    heartbeat_misses += 1
                    if heartbeat_misses >= 3:
                        log.info("WS 心跳连续失败 (%s)，判定半开连接并退出", sid)
                        break
                continue
            except RuntimeError:
                # 连接已被关闭（如重连截止回调 close、客户端断开后
                # application_state 已置 DISCONNECTED）：starlette 的
                # receive_text 对非 CONNECTED 状态抛 RuntimeError 而非
                # WebSocketDisconnect。视为正常断开，静默退出循环，
                # 不打印异常堆栈（否则每个被 close 过的连接都会产生
                # "WS 异常: not connected" 噪音日志）。
                break

            try:
                msg = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                await _send_json(ws, {"type": "error", "message": "无效的 JSON"})
                continue

            msg_type = msg.get("type", "")

            if msg_type == "submit":
                text = msg.get("text", "")
                if not text:
                    await _send_json(ws, {"type": "error", "message": "文本不能为空"})
                    continue
                # 静默切换执行策略：随轮次提交携带，与当前策略不同时内部下发
                # /permissions set（命令回显不暴露前端）。
                permission_mode = msg.get("permission_mode")
                # 真实交互：刷新「无操作驱逐」计时（页面开着超时不操作也释放，
                # 见 supervisor.touch_activity；WS 心跳/ping 不算活跃）。
                sup.touch_activity(sid)
                # 注入上传的需求说明文档：源文件路径 + read-document 解析提示。
                try:
                    live = sup.get(sid)
                except SessionNotFound:
                    live = None
                files = msg.get("files")
                user_prompt = text
                image_paths: list[str] = []
                # 编辑会话必须先有待改页面：与 REST 通道共用同一个校验函数，
                # 否则两条通道会给出不同结论（WS 放行、REST 报 400）。
                # 斜杠命令（/model 切换等）不是改造轮次，不参与校验；生成会话
                # 连目录都不解析，避免给每轮加一次无用的目录归位。
                if (
                    live is not None
                    and is_edit_session(live.session_type)
                    and not text.lstrip().startswith("/")
                ):
                    source_error = edit_source_error(
                        await resolve_req_dir_with_heal(live), live.session_type
                    )
                    if source_error:
                        await _send_json(ws, {"type": "error", "message": source_error})
                        continue
                if files and live is not None and not text.lstrip().startswith("/"):
                    # 目录名恒为 derive 快照 id（与容器内副本同名），不看当前
                    # 是否占用槽位；归位后再注入，否则源文件找不到会被静默跳过。
                    await resolve_req_dir(live)
                    await reconcile_requirement_docs(live)
                    # 三路分流（待改源码 / 现状截图 / 需求文档）统一在
                    # document_parser.build_attachment_context 内，勿在此另写一套。
                    ctx, image_paths = build_attachment_context(
                        Path(live.cwd), files,
                        session_id=getattr(live, "session_id", None),
                    )
                    if ctx:
                        text = ctx + "\n\n" + text
                task = asyncio.create_task(
                    _run_turn_stream(
                        sup, sid, text, permission_mode,
                        user_prompt=user_prompt, images=image_paths or None,
                    )
                )
                _turn_tasks.add(task)
                task.add_done_callback(_turn_tasks.discard)

            elif msg_type == "approve":
                request_id = msg.get("request_id", "")
                allowed = msg.get("allowed", False)
                reply = msg.get("reply")
                answer = msg.get("answer")
                log.info("WS approve frame (sid=%s rid=%s allowed=%s)", sid, request_id, allowed)
                # 审批也是真实交互（刷新无操作驱逐计时）
                sup.touch_activity(sid)
                try:
                    await sup.respond_approval(
                        sid, request_id, allowed=allowed, reply=reply, answer=answer
                    )
                except SessionNotFound:
                    break
            elif msg_type == "retry":
                await ws.close(code=1001, reason="客户端请求重连")
                return
            elif msg_type == "ping":
                await _send_json(ws, {"type": "pong", "ts": time.time()})
            elif msg_type == "interrupt":
                # 中断当前活跃轮次：真实交互（刷新无操作驱逐计时），由 supervisor
                # 经 adapter 向 oh 进程 stdin 写入 interrupt 帧取消当前轮次。
                # 注意：本分支此前缺失，前端停止按钮发来的 interrupt 帧被当成
                # 「未知消息类型」静默丢弃，导致终止功能完全无效。
                sup.touch_activity(sid)
                try:
                    await sup.interrupt(sid)
                except SessionNotFound:
                    await _send_json(ws, {"type": "error", "message": "会话不存在或已释放"})
                except Exception as exc:  # 防御：中断失败不影响连接
                    log.warning("interrupt 失败 (sid=%s): %s", sid, exc)
            else:
                log.debug("未知 WS 消息类型: %s", msg_type)

    except WebSocketDisconnect:
        pass
    except Exception:
        log.exception("WS 异常 (%s)", sid)
    finally:
        if deadline_task and not deadline_task.done():
            deadline_task.cancel()
        _detach()
        try:
            await ws.close()
        except RuntimeError:
            # 客户端已断开/连接已关闭：二次 close 会抛 RuntimeError，忽略。
            pass
