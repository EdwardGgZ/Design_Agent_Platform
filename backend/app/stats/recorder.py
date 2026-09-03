"""模块访问埋点的写入侧（按日聚合）。

与读取侧（``app/stats/aggregator.py``）分离：本模块只负责把一次"进入模块"
折算成对两张表的原子累加，**不写入每次点击的原始记录**。

设计要点（取代原 ``module_access_log``，后者一行一次点击、无上界增长）：

- ``module_access_daily``：一天一模块一行（约 1.1k 行/年），``access_count``
  是次数累计器，``active_user_count`` 是当日去重后的活跃用户数；
- ``module_access_user_mark``：一行一个用户（上界 = 用户数 × 模块数，恒定
  不增长）。``last_counted_day`` 用于判定"今天是否已计入"，实现**每天每人
  只去重一次** —— 不需要保存历史每一天的活跃明细；
- 归日固定 Asia/Shanghai 且在 Python 侧完成，不使用数据库日期函数，
  保证 PostgreSQL 与测试用 SQLite 行为一致；
- 写入全部是单行原子语句（条件 UPDATE / ON CONFLICT DO NOTHING），
  **无读-改-写**，并发下不会漏计也不会重复计数。
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ModuleAccessDaily, ModuleAccessUserMark
from app.stats.aggregator import today_in_tz


def _dialect_insert(db: AsyncSession, model: type):
    """返回当前方言下支持 ``on_conflict_*`` 的 insert 构造。

    PostgreSQL 与 SQLite 各自的 insert 构造都实现了 ``on_conflict_do_nothing``，
    但不共用基类，需按方言挑选（项目无 Alembic，生产 PG / 测试 SQLite）。
    """

    if db.get_bind().dialect.name == "postgresql":
        return pg_insert(model)
    return sqlite_insert(model)


async def record_access(
    db: AsyncSession,
    session_type: str,
    login_name: str,
    *,
    day: date | None = None,
) -> None:
    """记录一次模块访问（进入模块 +1）。

    ``day`` 省略时取当前 Asia/Shanghai 日期；测试可显式传入以构造历史数据。

    空 ``login_name`` 只累加 ``access_count``，不登记用户 —— 沿用"空名计入
    事件计数、不计入用户数"口径。
    """
    day = day or today_in_tz()

    # 1) 用户去重标记：每天每人只计一次。
    #    条件 UPDATE 命中（rowcount=1）说明上次计入日期早于今天 —— 今日首次；
    #    未命中则尝试插入，插入成功说明该用户首次出现，同样算今日首次。
    #    两条语句都是原子的，并发下不会同时判定为"首次"。
    new_today = False
    if login_name:
        res = await db.execute(
            update(ModuleAccessUserMark)
            .where(
                ModuleAccessUserMark.session_type == session_type,
                ModuleAccessUserMark.login_name == login_name,
                ModuleAccessUserMark.last_counted_day < day,
            )
            .values(last_counted_day=day)
        )
        new_today = res.rowcount == 1
        if not new_today:
            res = await db.execute(
                _dialect_insert(db, ModuleAccessUserMark)
                .values(
                    session_type=session_type,
                    login_name=login_name,
                    last_counted_day=day,
                )
                .on_conflict_do_nothing()
            )
            new_today = res.rowcount == 1

    # 2) 按日计数：先幂等补行，再原子 +1（拆成两步以避免 INSERT/UPDATE 竞态）。
    await db.execute(
        _dialect_insert(db, ModuleAccessDaily)
        .values(day=day, session_type=session_type, access_count=0, active_user_count=0)
        .on_conflict_do_nothing()
    )
    await db.execute(
        update(ModuleAccessDaily)
        .where(
            ModuleAccessDaily.day == day,
            ModuleAccessDaily.session_type == session_type,
        )
        .values(
            access_count=ModuleAccessDaily.access_count + 1,
            active_user_count=ModuleAccessDaily.active_user_count
            + (1 if new_today else 0),
        )
    )
    await db.commit()
