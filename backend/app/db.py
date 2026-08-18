"""数据库引擎与会话创建工厂（镜像 service/app/db.py）。

架构说明:
  除会话管理的 SQLite 后端外，不使用外键约束（让 ORM 把表当作文档来获取 JSON
  Entity 字段的 schema-on-read 语义）。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.config import settings

engine: AsyncEngine = create_async_engine(settings.db_url)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)
