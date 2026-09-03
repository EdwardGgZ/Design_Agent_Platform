"""共享 fixtures：内存 SQLite + 覆盖 get_db 的 ASGI 客户端。

stats 路由测试不触碰真实 PostgreSQL / MinIO / warm pool：
- 用 aiosqlite 内存库（StaticPool）承载 module_access_daily / module_access_user_mark
  / conversations 表；
- 通过 ``app.dependency_overrides`` 覆盖 ``app.deps.get_db``；
- 用 ``httpx.ASGITransport`` 直接调用 ASGI 应用（不触发 lifespan，避免连真实 DB）。
"""

from __future__ import annotations

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.deps import get_db
from app.main import app
from app.models import Base


@pytest_asyncio.fixture
async def db_session():
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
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
