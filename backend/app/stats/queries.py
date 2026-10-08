"""成果数（有产物的轮次）判定的单一来源。

背景（统计虚增根因）：
``ConversationTurn.artifacts`` 是 JSON 列且 SQLAlchemy 默认 ``none_as_null=False``
—— 未产出产物的轮次落库为 **JSON ``null``（文本 null，不是 SQL NULL）**。因此
``artifacts.is_not(None)``（等价 ``IS NOT NULL``）会把这类纯聊天轮也算进来，导致
「成果数 / 作品数」虚增；``json_typeof(artifacts) != 'null'`` 虽能排除 JSON null，
却挡不住旧的 ``_prune_artifact_turns`` 曾把纯聊天轮改写成的对象存根
``{"storage_key": null}``（该存根不是 JSON null，是对象）。

判据：真正生成过产物的轮，``_register_artifacts`` 必写 ``filename`` 键（现役与
已裁剪都保留该键）；纯聊天轮（JSON null）与脏存根（仅含 storage_key）都没有该键。
故以「``artifacts`` 含 ``filename`` 键」为唯一权威口径 —— 无需数据回填即可同时
修正新读取并把历史脏存根自动排除，且对 ``is_not(None)`` / ``json_typeof`` 两种
旧写法造成的偏差都免疫。
"""

from __future__ import annotations

from sqlalchemy.sql.elements import ColumnElement

from app.db.models import ConversationTurn


def has_artifact_clause() -> ColumnElement[bool]:
    """SQLAlchemy 布尔表达式：该轮是否真正产出过产物（成果数计入口径）。

    渲染为 PostgreSQL ``conversation_turns.artifacts -> 'filename' IS NOT NULL``
    （取顶层键 ``filename`` 的值，缺键/整列非对象时 ``->`` 返回 SQL NULL）：
    - 纯聊天轮（整列是 JSON null）→ ``->`` 得 NULL → 假（json null 无键）；
    - 历史脏存根 ``{"storage_key": null}`` → 无 filename 键 → ``->`` 得 NULL → 假；
    - 真正产物轮（现役或已裁剪）→ filename 键存在且为字符串 → ``->`` 非 NULL → 真
      （register 时必写 filename）。

    注：不用 ``.has_key()``——本仓 SQLAlchemy 版本的通用 JSON 比较器不提供该方法。
    """
    return ConversationTurn.artifacts["filename"].isnot(None)
