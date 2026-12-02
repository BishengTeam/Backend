"""nisp_batch_audit: trace NISP batch changes

Revision ID: nisp001_batch_audit
Revises: vweb004_anon_codes
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "nisp001_batch_audit"
down_revision = "vweb004_anon_codes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "nisp_batch_audit",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "batch_id",
            sa.BigInteger(),
            sa.ForeignKey("nisp_exam_batch.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "plan_id",
            sa.Integer(),
            sa.ForeignKey("plan.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("action", sa.String(48), nullable=False),
        sa.Column(
            "actor_admin_id",
            sa.Integer(),
            sa.ForeignKey("admin_user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "summary",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_nisp_batch_audit_batch",
        "nisp_batch_audit",
        ["batch_id", "created_at"],
    )
    op.create_index(
        "ix_nisp_batch_audit_action",
        "nisp_batch_audit",
        ["action", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_nisp_batch_audit_action", table_name="nisp_batch_audit")
    op.drop_index("ix_nisp_batch_audit_batch", table_name="nisp_batch_audit")
    op.drop_table("nisp_batch_audit")
