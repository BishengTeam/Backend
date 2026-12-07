"""cert_exchange: AI 安全竞赛换证中心批次、成绩名单、查询审计

Revision ID: cex001_cert_exchange
Revises: certrefund001_refund_reject
"""

from alembic import op
import sqlalchemy as sa


revision = "cex001_cert_exchange"
down_revision = "certrefund001_refund_reject"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cert_exchange_batch",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("title", sa.String(128), nullable=False),
        sa.Column("direction_code", sa.String(16), nullable=False, server_default="SCSA-T"),
        sa.Column("pass_score", sa.Integer(), nullable=False, server_default="600"),
        sa.Column("fee_cents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("notice", sa.Text(), nullable=True),
        sa.Column("wechat_id", sa.String(64), nullable=True),
        sa.Column("qr_image_url", sa.String(512), nullable=True),
        sa.Column("bank_account", sa.JSON(), nullable=True),
        sa.Column("open_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("close_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('draft', 'open', 'closed')", name="ck_cert_exchange_batch_status"
        ),
        sa.CheckConstraint(
            "pass_score >= 0 AND fee_cents >= 0", name="ck_cert_exchange_batch_amounts"
        ),
    )
    op.create_index(
        "ix_cert_exchange_batch_status", "cert_exchange_batch", ["status"]
    )

    op.create_table(
        "cert_exchange_candidate",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("batch_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("phone", sa.String(11), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("qq", sa.String(32), nullable=True),
        sa.Column("id_card", sa.String(32), nullable=True),
        sa.Column("school", sa.String(128), nullable=True),
        sa.Column("import_id", sa.String(36), nullable=True),
        sa.Column("source_row", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["batch_id"], ["cert_exchange_batch.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint(
            "batch_id", "phone", name="uq_cert_exchange_candidate_batch_phone"
        ),
    )
    op.create_index(
        "ix_cert_exchange_candidate_lookup",
        "cert_exchange_candidate",
        ["batch_id", "name", "phone"],
    )

    op.create_table(
        "cert_exchange_query_log",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("batch_id", sa.Integer(), nullable=False),
        sa.Column("candidate_id", sa.Integer(), nullable=True),
        sa.Column("name_hash", sa.String(64), nullable=False),
        sa.Column("phone_hash", sa.String(64), nullable=False),
        sa.Column("matched", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("result_score", sa.Integer(), nullable=True),
        sa.Column("ip", sa.String(64), nullable=True),
        sa.Column("user_agent", sa.String(512), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["batch_id"], ["cert_exchange_batch.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["candidate_id"], ["cert_exchange_candidate.id"], ondelete="SET NULL"
        ),
    )
    op.create_index(
        "ix_cert_exchange_query_log_user_id", "cert_exchange_query_log", ["user_id"]
    )
    op.create_index(
        "ix_cert_exchange_query_log_batch_created",
        "cert_exchange_query_log",
        ["batch_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_cert_exchange_query_log_batch_created", table_name="cert_exchange_query_log")
    op.drop_index("ix_cert_exchange_query_log_user_id", table_name="cert_exchange_query_log")
    op.drop_table("cert_exchange_query_log")
    op.drop_index("ix_cert_exchange_candidate_lookup", table_name="cert_exchange_candidate")
    op.drop_table("cert_exchange_candidate")
    op.drop_index("ix_cert_exchange_batch_status", table_name="cert_exchange_batch")
    op.drop_table("cert_exchange_batch")
