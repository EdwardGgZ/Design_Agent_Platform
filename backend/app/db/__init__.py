"""数据库层统一包（SQL 侧）。

所有 SQL 数据库相关代码收敛在本包内：

- ``engine.py``：异步 engine 与会话工厂；
- ``models.py``：ORM 模型 / 枚举；
- ``init.py``：启动期幂等建表与补索引（项目无 Alembic）。

对外引用约定：

- 引擎 / 会话工厂 / 依赖 / 初始化： ``from app.db import engine, SessionLocal,
  get_db, init_db``;
- 模型与枚举： ``from app.db.models import Conversation, SessionType, ...``。
"""

from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.engine import SessionLocal, engine
from app.db.init import init_db

__all__ = ["engine", "SessionLocal", "AsyncSession", "get_db", "init_db"]


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI 依赖注入：提供数据库会话，请求结束后自动关闭。"""
    async with SessionLocal() as session:
        yield session
