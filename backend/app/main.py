"""设计 Agent 后端的 FastAPI 应用入口（精简启动版）。"""

from contextlib import asynccontextmanager
import asyncio
import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.observability.logging import configure_logging

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()

    # 自动建表
    try:
        from app.db import engine as db_engine
        from app.models import Base

        async with db_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.info("数据库表已就绪")
    except Exception as exc:
        logger.warning("自动建表跳过: %s", exc)

    # 显式幂等迁移：模块访问的按日聚合表（access_count / active_user_count 数据源）
    # 与用户去重标记表（累计活跃量 active_user_count 数据源）。项目无 Alembic，
    # 用幂等 DDL
    # 显式保证表存在（可安全重复执行，重启不报错）。
    #
    # 取代原 module_access_log（一行一次点击，无上界增长）：现在每次进入模块
    # 只原子累加一个数字，行数只随天数增长（一天最多 3 行，约 1.1k 行/年）；
    # 用户去重标记一行一个用户，恒定不增长。
    try:
        from sqlalchemy import text as sa_text

        async with db_engine.begin() as conn:
            for ddl in (
                """
                CREATE TABLE IF NOT EXISTS module_access_daily (
                    day DATE NOT NULL,
                    session_type VARCHAR(32) NOT NULL,
                    access_count BIGINT NOT NULL DEFAULT 0,
                    active_user_count BIGINT NOT NULL DEFAULT 0,
                    PRIMARY KEY (day, session_type)
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS module_access_user_mark (
                    session_type VARCHAR(32) NOT NULL,
                    login_name VARCHAR(128) NOT NULL,
                    last_counted_day DATE NOT NULL,
                    PRIMARY KEY (session_type, login_name)
                )
                """,
            ):
                await conn.execute(sa_text(ddl))
        logger.info("模块访问统计表迁移就绪")
    except Exception as exc:
        logger.warning("模块访问统计表迁移跳过: %s", exc)

    # 显式幂等迁移：按日统计（GET /v1/stats/daily）所需的时间范围索引。
    # 注意 ``create_all`` **只建缺失的表，不会给已存在的表补索引**，所以这两个
    # 索引必须显式创建（项目无 Alembic）。按日统计按时间窗口扫描，且不带
    # login_name / session_type 前缀，既有复合索引无法命中。
    # （模块访问侧已改为按 day 主键范围扫描，不再需要额外索引。）
    try:
        from sqlalchemy import text as sa_text

        async with db_engine.begin() as conn:
            for ddl in (
                "CREATE INDEX IF NOT EXISTS ix_conversations_created_at "
                "ON conversations (created_at)",
                "CREATE INDEX IF NOT EXISTS ix_conversation_turns_started_at "
                "ON conversation_turns (started_at)",
            ):
                await conn.execute(sa_text(ddl))
        logger.info("按日统计索引迁移就绪")
    except Exception as exc:
        logger.warning("按日统计索引迁移跳过: %s", exc)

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

    # 预暖池：服务启动即预热 N 个容器（warm_pool 模式）。
    # 三技能模块共用同一池，启动后便常驻容器，无需首个会话触发。
    warm_pool_ref = None
    if settings.session_runtime == "warm_pool":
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

    yield

    # 优雅关闭：先拆除所有活跃会话（回收 oh 子进程/容器，否则进程模式
    # 下子进程成孤儿），再关预暖池与数据库引擎。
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
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=[
        "X-User-Login-Name",
        "X-User-Name",
        "Content-Type",
    ],
)


@app.middleware("http")
async def user_identity_middleware(request: Request, call_next):
    if request.url.path in ("/healthz", "/readyz", "/metrics"):
        return await call_next(request)
    request.state.actor_key_id = None
    request.state.user_login_name = request.headers.get("X-User-Login-Name", "")
    request.state.user_name = request.headers.get("X-User-Name", "")
    return await call_next(request)


# 挂载共用路由
from app.routers import health, sessions, ws, saved_artifacts, stats  # noqa: E402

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
