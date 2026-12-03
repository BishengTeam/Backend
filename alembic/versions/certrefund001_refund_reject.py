"""cert_refund_reject: allow refund rejection and record review scope

Revision ID: certrefund001_refund_reject
Revises: nisp001_batch_audit
"""

from alembic import op
import sqlalchemy as sa

revision = "certrefund001_refund_reject"
down_revision = "nisp001_batch_audit"
branch_labels = None
depends_on = None


def _add_refund_columns(table: str) -> None:
    op.add_column(
        table,
        sa.Column(
            "requested_scope",
            sa.String(16),
            nullable=False,
            server_default="info",
        ),
    )
    op.add_column(table, sa.Column("decided_scope", sa.String(16), nullable=True))
    op.add_column(
        table,
        sa.Column(
            "rejected_by_admin_id",
            sa.Integer(),
            sa.ForeignKey("admin_user.id"),
            nullable=True,
        ),
    )
    op.add_column(
        table,
        sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(table, sa.Column("rejection_reason", sa.Text(), nullable=True))


def _drop_refund_columns(table: str) -> None:
    op.drop_column(table, "rejection_reason")
    op.drop_column(table, "rejected_at")
    op.drop_column(table, "rejected_by_admin_id")
    op.drop_column(table, "decided_scope")
    op.drop_column(table, "requested_scope")


def upgrade() -> None:
    op.drop_constraint("ck_h3c_refund_status", "h3c_refund_request", type_="check")
    op.create_check_constraint(
        "ck_h3c_refund_status",
        "h3c_refund_request",
        "status IN ('requested','approved','processing','succeeded','failed','rejected')",
    )
    op.drop_constraint("ck_nisp_refund_status", "nisp_refund_request", type_="check")
    op.create_check_constraint(
        "ck_nisp_refund_status",
        "nisp_refund_request",
        "status IN ('requested','approved','processing','succeeded','failed','rejected')",
    )

    _add_refund_columns("h3c_refund_request")
    _add_refund_columns("nisp_refund_request")

    op.add_column(
        "h3c_review",
        sa.Column(
            "review_scope",
            sa.String(16),
            nullable=False,
            server_default="info",
        ),
    )
    op.add_column(
        "nisp_review",
        sa.Column(
            "review_scope",
            sa.String(16),
            nullable=False,
            server_default="info",
        ),
    )


def downgrade() -> None:
    op.drop_column("nisp_review", "review_scope")
    op.drop_column("h3c_review", "review_scope")

    _drop_refund_columns("nisp_refund_request")
    _drop_refund_columns("h3c_refund_request")

    op.drop_constraint("ck_nisp_refund_status", "nisp_refund_request", type_="check")
    op.create_check_constraint(
        "ck_nisp_refund_status",
        "nisp_refund_request",
        "status IN ('requested','approved','processing','succeeded','failed')",
    )
    op.drop_constraint("ck_h3c_refund_status", "h3c_refund_request", type_="check")
    op.create_check_constraint(
        "ck_h3c_refund_status",
        "h3c_refund_request",
        "status IN ('requested','approved','processing','succeeded','failed')",
    )
