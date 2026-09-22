"""启动期数据库初始化（无 Alembic 的幂等建表 / 补索引 / 补列）。

策略：
- 表结构单一真相 = ``app/db/models.py`` 的 ``Base.metadata``，这里用
  ``create_all`` 幂等创建全部**缺失**的表（conversations / conversation_turns /
  module_access_daily / module_access_user_mark 均注册于 metadata 内，
  无需手写建表 DDL）；
- ``create_all`` **只建缺失的表、不会给已存在的表补索引**，因此按日统计
  （GET /v1/stats/daily）所需的时间范围索引在此显式 ``CREATE INDEX IF NOT EXISTS``
  兜底 —— 覆盖"表在、代码后来才加索引"的原地升级路径（生产 / 共享库不删库）；
- 同理 ``create_all`` 也不会给已存在的表**加列**，新增列（如
  ``conversations.title``）在此显式 ``ALTER TABLE ... ADD COLUMN IF NOT EXISTS``；
- 全部语句幂等，重启可安全重复执行，不依赖数据库日期函数。

调用方：``main.py`` lifespan（失败不致命，服务照常启动）。
"""

from __future__ import annotations

import logging

from sqlalchemy import text

from app.db.engine import engine
from app.db.models import Base

logger = logging.getLogger(__name__)


async def init_db() -> None:
    """幂等建表 + 补时间范围索引（启动时调用一次）。"""
    # 1) 建缺失的表（含模块访问按日聚合与用户去重标记两张统计表）。
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # 2) 补时间范围索引：按日统计按时间窗口扫描，且不带 login_name /
    #    session_type 前缀，既有复合索引无法命中。
    #    （模块访问侧已改为按 day 主键范围扫描，不再需要额外索引。）
    async with engine.begin() as conn:
        for ddl in (
            "CREATE INDEX IF NOT EXISTS ix_conversations_created_at "
            "ON conversations (created_at)",
            "CREATE INDEX IF NOT EXISTS ix_conversation_turns_started_at "
            "ON conversation_turns (started_at)",
        ):
            await conn.execute(text(ddl))

    # 3) 补列（原地升级）：``create_all`` 只建缺失的表，**不会**给已存在的表
    #    加列 —— 生产 / 共享库不删库，新增列需显式 ALTER 兜底（PostgreSQL
    #    支持 IF NOT EXISTS，重复执行安全）。conversations.title = 用户自定义
    #    会话标题（PATCH /v1/sessions/{sid} 重命名）。
    async with engine.begin() as conn:
        for ddl in (
            "ALTER TABLE conversations ADD COLUMN IF NOT EXISTS title VARCHAR(100)",
        ):
            await conn.execute(text(ddl))

    logger.info("数据库初始化完成：建表 + 时间范围索引 + 补列就绪")
