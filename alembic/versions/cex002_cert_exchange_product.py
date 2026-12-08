"""cert_exchange_batch: bind certification product

Revision ID: cex002_cert_exchange_product
Revises: cex001_cert_exchange
Create Date: 2026-12-08
"""

from alembic import op
import sqlalchemy as sa

revision = "cex002_cert_exchange_product"
down_revision = "cex001_cert_exchange"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cert_exchange_batch",
        sa.Column("cert_product_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_cert_exchange_batch_product",
        "cert_exchange_batch",
        "cert_product",
        ["cert_product_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_cert_exchange_batch_product",
        "cert_exchange_batch",
        ["cert_product_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_cert_exchange_batch_product", table_name="cert_exchange_batch")
    op.drop_constraint(
        "fk_cert_exchange_batch_product",
        "cert_exchange_batch",
        type_="foreignkey",
    )
    op.drop_column("cert_exchange_batch", "cert_product_id")
