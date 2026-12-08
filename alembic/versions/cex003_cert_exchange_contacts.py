"""cert_exchange_batch: QQ / phone / email contact methods

Revision ID: cex003_cert_exchange_contacts
Revises: cex002_cert_exchange_product
"""

from alembic import op
import sqlalchemy as sa


revision = "cex003_cert_exchange_contacts"
down_revision = "cex002_cert_exchange_product"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cert_exchange_batch",
        sa.Column("contact_qq", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "cert_exchange_batch",
        sa.Column("contact_phone", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "cert_exchange_batch",
        sa.Column("contact_email", sa.String(length=128), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("cert_exchange_batch", "contact_email")
    op.drop_column("cert_exchange_batch", "contact_phone")
    op.drop_column("cert_exchange_batch", "contact_qq")
