"""共享 fixtures：真实 PostgreSQL 测试库（默认 ``dap_test``）+ 覆盖 get_db 的 ASGI 客户端。

stats 路由测试不触碰真实 ``dap`` 库 / MinIO / warm pool：
- 测试库名默认把连接 URL 的数据库名替换为 ``dap_test``（可用
  ``TEST_DATABASE_NAME`` / ``TEST_DATABASE_URL`` 覆盖）；库不存在时自动创建；
- 每个用例 ``drop_all`` + ``create_all`` 重置表，用例间完全隔离 ——
  每个用例都从全新空表开始（生产与单测同方言 PostgreSQL）；
- 通过 ``app.dependency_overrides`` 覆盖 ``app.db.get_db``；
- 用 ``httpx.ASGITransport`` 直接调用 ASGI 应用（不触发 lifespan，避免连真实依赖）。
"""

from __future__ import annotations

import os

import asyncpg
import httpx
import pytest_asyncio
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.db import get_db
from app.db.models import Base
from app.main import app


def _base_url() -> str:
    """单测数据库连接 URL：显式 TEST_DATABASE_URL 优先，否则沿用 DB_URL 配置。"""
    return os.getenv("TEST_DATABASE_URL") or settings.db_url


def _test_url() -> str:
    """指向测试库的连接（库名可经 TEST_DATABASE_NAME 覆盖）。

    MUST 用 ``render_as_string(hide_password=False)``：``str(URL)`` 自
    SQLAlchemy 2.0 起把密码渲染为 ``***``，直接 str() 会让驱动拿字面量
    ``***`` 去认证，全量用例都会 InvalidPasswordError。
    """
    name = os.getenv("TEST_DATABASE_NAME", "dap_test")
    return make_url(_base_url()).set(database=name).render_as_string(
        hide_password=False
    )


def _test_db_name() -> str:
    return os.getenv("TEST_DATABASE_NAME", "dap_test")


@pytest_asyncio.fixture(scope="session", autouse=True)
async def _ensure_test_db():
    """确保测试库存在（幂等：连 postgres 维护库，不存在才 CREATE DATABASE）。

    直接用 asyncpg 连接：其连接在未显式开启事务时逐语句自动提交，
    ``CREATE DATABASE`` 无需也不能包在显式事务内。
    """
    url = make_url(_base_url())
    conn = await asyncpg.connect(
        host=url.host,
        port=url.port or 5432,
        user=url.username,
        password=url.password,
        database="postgres",
    )
    try:
        exists = await conn.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1", _test_db_name()
        )
        if not exists:
            await conn.execute(f'CREATE DATABASE "{_test_db_name()}"')
    finally:
        await conn.close()


@pytest_asyncio.fixture
async def db_session(_ensure_test_db):
    engine = create_async_engine(_test_url())
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as session:
        yield session
    await engine.dispose()


@pytest_asyncio.fixture
async def client(db_session):
    async def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()
