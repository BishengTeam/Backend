"""后台可配置的人社职业工种目录与申报路径配置。

Revision ID: rsh010_occupation_catalog
Revises: rsh009_project_options

目录数据首次使用时由服务按现有静态目录幂等初始化；本迁移只创建表结构，
不改变已有项目、批次和报名版本中冻结的配置。
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "rsh010_occupation_catalog"
down_revision: str | Sequence[str] | None = "rsh009_project_options"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "renshe_occupation",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("occupation_title", sa.String(length=128), nullable=False),
        sa.Column("occupation_name", sa.String(length=128), nullable=False),
        sa.Column("official_code", sa.String(length=64), nullable=False),
        sa.Column("related_majors", sa.Text(), nullable=False),
        sa.Column("related_occupations", sa.Text(), nullable=False),
        sa.Column("institution_types", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("ever_available", sa.Boolean(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key", name="uq_renshe_occupation_key"),
    )
    op.create_table(
        "renshe_occupation_path",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("occupation_id", sa.Integer(), nullable=False),
        sa.Column("grade", sa.Integer(), nullable=False),
        sa.Column("application_type", sa.String(length=16), nullable=False),
        sa.Column("path_key", sa.String(length=32), nullable=False),
        sa.Column("condition_text", sa.Text(), nullable=False),
        sa.Column("export_condition_text", sa.Text(), nullable=True),
        sa.Column("materials", sa.JSON(), nullable=False),
        sa.Column("review_checks", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["occupation_id"], ["renshe_occupation.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("occupation_id", "grade", "path_key", name="uq_renshe_occupation_path"),
    )
    op.create_index("ix_renshe_occupation_path_occupation_id", "renshe_occupation_path", ["occupation_id"])


def downgrade() -> None:
    op.drop_index("ix_renshe_occupation_path_occupation_id", table_name="renshe_occupation_path")
    op.drop_table("renshe_occupation_path")
    op.drop_table("renshe_occupation")
