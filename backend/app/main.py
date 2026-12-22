"""设计 Agent 后端的 FastAPI 应用入口（精简启动版）。"""

from contextlib import asynccontextmanager
import asyncio
import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import settings
from app.observability.logging import configure_logging

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()

    # 数据库初始化：幂等建表 + 补时间范围索引。逻辑收敛于 app/db/ 包
    # （app/db/init.py；无 Alembic，全部幂等，重启可安全重复执行）。
    # 失败不致命 —— 服务照常启动，避免把"建表问题"放大成"服务不可用"。
    try:
        from app.db import init_db

        await init_db()
    except Exception as exc:
        logger.warning("数据库初始化跳过: %s", exc)

    # 预热 MinIO SessionStore（ensure bucket + ILM）：池容器会话存档与前端
    # artifact 上传均直接写入 MinIO Bucket，服务重启（尤其删除 data 重建）
    # 后必须启动即建桶，否则首个会话停用时 put_object 抛 NoSuchBucket，
    # 整个存档中断导致会话快照丢失、恢复失败。
    try:
        from app.store.session import SessionStore

        SessionStore()
        logger.info("MinIO SessionStore 预热完成")
    except Exception as exc:
        logger.warning("MinIO SessionStore 预热跳过: %s", exc)

    # 追踪（可选，缺失依赖时静默跳过）
    try:
        from app.observability.tracing import setup_tracing

        setup_tracing(app)
    except Exception:
        pass

    # 启动收敛：后端重启后，把 DB 中孤儿 LIVE 会话降级为 COLD
    # （reconcile_stale_live），否则前端重连时因 status != COLD 被拒
    # （“会话未处于可恢复状态”），会话将永远无法恢复。
    try:
        from app.session.supervisor import get_supervisor

        moved = await get_supervisor().reconcile_stale_live()
        if moved:
            logger.info("启动收敛：已将 %d 个孤儿 LIVE 会话降级为 COLD", moved)
    except Exception as exc:
        logger.warning("启动收敛跳过: %s", exc)

    # 预暖池：服务启动即预热 N 个容器。
    # 三技能模块共用同一池，启动后便常驻容器，无需首个会话触发。
    warm_pool_ref = None
    try:
        from app.pool.manager import get_warm_pool

        warm_pool_ref = await get_warm_pool()
        logger.info("预热池已启动（%d 个容器常驻）", settings.warm_pool_size)
    except Exception as exc:
        logger.warning("预热池初始化失败，将退化为首个会话懒加载: %s", exc)
        warm_pool_ref = None

    # 会话日志保留：启动清理一次 + 每 24h 定期清理（删除超过保留天数的
    # data/logs/*.log，best-effort）。保留判定按文件最后修改时间，活跃
    # 会话持续写入不会被误删。
    async def _log_cleanup_loop() -> None:
        while True:
            try:
                from app.session.session_log import cleanup_old_logs

                removed = cleanup_old_logs(settings.log_retention_days)
                if removed:
                    logger.info(
                        "会话日志清理：删除 %d 个超过 %d 天的文件",
                        removed, settings.log_retention_days,
                    )
            except Exception as exc:
                logger.warning("会话日志清理失败: %s", exc)
            await asyncio.sleep(86400)

    cleanup_task = asyncio.create_task(_log_cleanup_loop())

    # API Key 热更新：主节点定时拉取内网 Key，推送到全部预暖容器。
    # 未显式启用时完全不启动，行为与改动前一致。
    apikey_task = None
    if settings.apikey_hot_update_enabled and settings.apikey_service_url.strip():
        from app.services.apikey_updater import periodic_apikey_updater

        apikey_task = asyncio.create_task(periodic_apikey_updater())
        logger.info("API Key 热更新任务已启动")
    else:
        logger.info("API Key 热更新未启用")

    yield

    # 优雅关闭：先拆除所有活跃会话（回收 oh 子进程/容器，否则进程模式
    # 下子进程成孤儿），再关预暖池与数据库引擎。
    if apikey_task is not None:
        apikey_task.cancel()
        try:
            await apikey_task
        except asyncio.CancelledError:
            pass
    cleanup_task.cancel()
    try:
        await cleanup_task
    except asyncio.CancelledError:
        pass
    try:
        from app.session.supervisor import get_supervisor

        await get_supervisor().shutdown_all()
    except Exception:
        logger.warning("关闭会话失败", exc_info=True)
    try:
        if warm_pool_ref is not None:
            await warm_pool_ref.shutdown()
    except Exception:
        pass
    try:
        from app import db

        await db.engine.dispose()
    except Exception:
        pass


app = FastAPI(
    title="Design Agent Backend",
    version="0.1.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

# CORS
_cors_origins = (
    [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    if settings.cors_origins
    else []
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=bool(_cors_origins),
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "X-User-Login-Name",
        "X-User-Name",
        "X-Linked-Org-Name",
        "Content-Type",
    ],
)


@app.middleware("http")
async def user_identity_middleware(request: Request, call_next):
    # 诊断：在路由处理之前记录所有 /files 请求到达后端时的原始 query。
    # 位置在参数校验之前，因此 DELETE 因缺少 filename 报 422 时同样会打印。
    # 用途：定位「删除文件的 filename 参数在哪一层丢失」——
    #   raw_query 有 filename → 参数到了后端，问题在后端解析；
    #   raw_query 为空 → 参数在客户端→网关→后端之间被剥掉。
    if request.url.path.endswith("/files"):
        logger.info(
            "[DIAG-FILES] method=%s raw_query=%r url=%r",
            request.method,
            request.scope.get("query_string", b""),
            str(request.url),
        )
    if request.url.path in ("/healthz", "/readyz", "/metrics"):
        return await call_next(request)
    request.state.actor_key_id = None
    request.state.user_login_name = request.headers.get("X-User-Login-Name", "")
    # 中文姓名 / 机构名：主来源是「创建会话」的 JSON body（请求头值的字符集
    # 只有 ISO-8859-1，中文会被浏览器拒绝），这里保留头读取仅作兼容兜底。
    request.state.user_name = request.headers.get("X-User-Name", "")
    request.state.linked_org_name = request.headers.get("X-Linked-Org-Name", "")
    return await call_next(request)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """兜底所有未捕获异常：面向用户只回中文 500，不暴露英文堆栈/内部错误。

    FastAPI 默认会给「Internal Server Error」英文 body；容器侧英文错误体
    （如 RuntimeError 携带的英文响应）一旦冒泡也会落到这里。统一转中文，
    原始异常只进日志，保证前端永远不会看到英文报错。
    """
    logger.exception("未处理异常 (path=%s): %s", request.url.path, exc)
    return JSONResponse(status_code=500, content={"detail": "模型正在忙碌，请稍后重试"})


# 挂载共用路由
from app.routers import apikey, health, sessions, ws, saved_artifacts, stats  # noqa: E402

app.include_router(apikey.router)
app.include_router(health.router)
app.include_router(sessions.router)
app.include_router(ws.router, prefix="/v1/sessions")
app.include_router(saved_artifacts.router)
app.include_router(stats.router)

# 自动发现并注册插件路由（各功能模块独立管理）
from app.plugins.registry import PLUGIN_REGISTRY  # noqa: E402

for plugin_name, (router, tags) in PLUGIN_REGISTRY.items():
    app.include_router(router, tags=tags)
    logger.info("已挂载插件路由: %s (tags=%s)", plugin_name, tags)

# metrics（可选）
try:
    from app.observability.metrics import metrics_router  # noqa: E402

    app.include_router(metrics_router)
except Exception:
    pass
