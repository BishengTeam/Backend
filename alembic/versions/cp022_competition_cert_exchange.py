"""competition.show_cert_exchange（详情页「我要换证」入口开关）

Revision ID: cp022_comp_cert_exchange
Revises: cex005_cert_exchange_cover
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = 'cp022_comp_cert_exchange'
down_revision: str | Sequence[str] = 'cex005_cert_exchange_cover'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        'competition',
        sa.Column(
            'show_cert_exchange',
            sa.Boolean(),
            nullable=False,
            server_default=sa.text('false'),
        ),
    )


def downgrade() -> None:
    op.drop_column('competition', 'show_cert_exchange')
