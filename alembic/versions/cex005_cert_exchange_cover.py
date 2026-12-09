"""cert_exchange_batch: entry card cover image

Revision ID: cex005_cert_exchange_cover
Revises: cex004_cert_exchange_archive
"""

from alembic import op
import sqlalchemy as sa


revision = "cex005_cert_exchange_cover"
down_revision = "cex004_cert_exchange_archive"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cert_exchange_batch",
        sa.Column("cover_url", sa.String(length=512), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("cert_exchange_batch", "cover_url")
