"""数据库引擎与会话创建工厂（镜像 service/app/db.py）。

架构说明:
  模型不声明外键约束 —— 表间靠 ``id`` / ``login_name`` / ``conversation_id``
  等字段在应用侧逻辑关联，各表可独立建删（``create_all`` / 测试重置无需
  关心依赖顺序）；``Entity`` 的 JSON 字段按 schema-on-read 当作文档读取。
  统一使用 PostgreSQL，时间戳列用 TIMESTAMPTZ，时区语义全链路一致
  （折算口径见 ``app/stats/``）。

engine / models / init / get_db 均位于数据库层统一包 ``app/db/``（见包文档）。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.config import settings

engine: AsyncEngine = create_async_engine(settings.db_url)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)
