"""cert_exchange_batch: archive state + recycle bin columns

批次归档：status 增加 archived；进入回收站后用 RecycleBinMixin 的
deleted_at / restore_until 做 30 天倒计时。

Revision ID: cex004_cert_exchange_archive
Revises: cex003_cert_exchange_contacts
"""

from alembic import op
import sqlalchemy as sa


revision = "cex004_cert_exchange_archive"
down_revision = "cex003_cert_exchange_contacts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cert_exchange_batch",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "cert_exchange_batch",
        sa.Column("restore_until", sa.DateTime(timezone=True), nullable=True),
    )
    op.drop_constraint(
        "ck_cert_exchange_batch_status", "cert_exchange_batch", type_="check"
    )
    op.create_check_constraint(
        "ck_cert_exchange_batch_status",
        "cert_exchange_batch",
        "status IN ('draft', 'open', 'closed', 'archived')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_cert_exchange_batch_status", "cert_exchange_batch", type_="check"
    )
    op.create_check_constraint(
        "ck_cert_exchange_batch_status",
        "cert_exchange_batch",
        "status IN ('draft', 'open', 'closed')",
    )
    op.drop_column("cert_exchange_batch", "restore_until")
    op.drop_column("cert_exchange_batch", "deleted_at")
