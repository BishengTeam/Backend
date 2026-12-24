"""认证产品软删除：进入全后台统一回收站。

Revision ID: cp025_cert_product_recycle_bin
Revises: rsh010_occupation_catalog

产品删除后保留原始行与批次、订单、报名、考试安排等历史引用，
30 自然日内可在回收站恢复；到期由统一清理任务按引用情况物理删除或墓碑化。
"""

from alembic import op
import sqlalchemy as sa


revision = "cp025_cert_product_recycle_bin"
down_revision = "rsh010_occupation_catalog"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cert_product", sa.Column("deleted_at", sa.DateTime(timezone=True))
    )
    op.add_column(
        "cert_product", sa.Column("restore_until", sa.DateTime(timezone=True))
    )
    op.create_index(
        "ix_cert_product_deleted_at",
        "cert_product",
        ["deleted_at"],
        postgresql_where=sa.text("deleted_at IS NULL"),
        sqlite_where=sa.text("deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_cert_product_deleted_at", table_name="cert_product")
    op.drop_column("cert_product", "restore_until")
    op.drop_column("cert_product", "deleted_at")
