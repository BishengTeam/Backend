"""释放题库模块/知识点墓碑占用的名称（quiz024）。

回收站彻底删除的模块、知识点会转墓碑保留行（被题目/知识点外键引用）。
此前墓碑只改写展示名 ``name``，唯一索引与导入预检使用的
``normalized_name`` / ``name_reserved`` 未释放，导致同名模块、知识点
永远无法重建或重新导入，且墓碑不可恢复。

代码修复见 ``app/services/recycle_bin.py`` 的 tombstone_fields；
本迁移回填历史墓碑，使原名称可复用。
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "quiz024"
down_revision: str | Sequence[str] = "tkt001_ticket_assignment"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for table in ("quiz_module", "quiz_knowledge_point"):
        op.execute(
            sa.text(
                f"UPDATE {table} SET name_reserved = false "
                "WHERE status = 'deleted' AND restore_until IS NULL "
                "AND name_reserved = true"
            )
        )


def downgrade() -> None:
    # 已释放的名称不再回收，否则会重新阻塞同名创建/导入。
    pass
