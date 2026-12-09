"""competition.cert_exchange_url（换证登记表链接，后台按赛事配置）

Revision ID: cp023_comp_cert_exchange_url
Revises: cp022_comp_cert_exchange
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = 'cp023_comp_cert_exchange_url'
down_revision: str | Sequence[str] = 'cp022_comp_cert_exchange'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        'competition',
        sa.Column('cert_exchange_url', sa.String(length=512), nullable=True),
    )


def downgrade() -> None:
    op.drop_column('competition', 'cert_exchange_url')
