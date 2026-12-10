"""cert_exchange_batch: bind the corresponding competition

Revision ID: cp024_cert_exchange_competition
Revises: cp023_comp_cert_exchange_url
Create Date: 2026-12-10
"""

from alembic import op
import sqlalchemy as sa

revision = "cp024_cert_exchange_competition"
down_revision = "cp023_comp_cert_exchange_url"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cert_exchange_batch",
        sa.Column("competition_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_cert_exchange_batch_competition",
        "cert_exchange_batch",
        "competition",
        ["competition_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_cert_exchange_batch_competition",
        "cert_exchange_batch",
        ["competition_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_cert_exchange_batch_competition", table_name="cert_exchange_batch"
    )
    op.drop_constraint(
        "fk_cert_exchange_batch_competition",
        "cert_exchange_batch",
        type_="foreignkey",
    )
    op.drop_column("cert_exchange_batch", "competition_id")
