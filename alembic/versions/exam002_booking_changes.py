"""考场预约记录增加改期次数。

Revision ID: exam002_booking_changes
Revises: cp025_cert_product_recycle_bin
"""

from alembic import op
import sqlalchemy as sa


revision = "exam002_booking_changes"
down_revision = "cp025_cert_product_recycle_bin"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "exam_booking",
        sa.Column(
            "change_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )


def downgrade() -> None:
    op.drop_column("exam_booking", "change_count")
