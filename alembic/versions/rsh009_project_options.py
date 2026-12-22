"""人社项目同版本多申报路径配置与批次选项。

Revision ID: rsh009_project_options
Revises: quiz024
"""

from alembic import op
import sqlalchemy as sa


revision = "rsh009_project_options"
down_revision = "quiz024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "renshe_project_config",
        sa.Column("option_key", sa.String(160), nullable=True),
    )
    op.execute(
        "UPDATE renshe_project_config SET option_key = "
        "COALESCE(NULLIF(config->>'selection_id', ''), 'legacy') "
        "WHERE option_key IS NULL"
    )
    op.alter_column(
        "renshe_project_config",
        "option_key",
        nullable=False,
        server_default="legacy",
    )
    op.drop_constraint(
        "uq_renshe_project_version", "renshe_project_config", type_="unique"
    )
    op.create_unique_constraint(
        "uq_renshe_project_option",
        "renshe_project_config",
        ["product_id", "version", "option_key"],
    )
    op.drop_constraint(
        "uq_renshe_batch_project", "renshe_batch_project", type_="unique"
    )
    op.create_unique_constraint(
        "uq_renshe_batch_project_config",
        "renshe_batch_project",
        ["plan_id", "config_id"],
    )


def downgrade() -> None:
    if not op.get_context().as_sql:
        db = op.get_bind()
        duplicate_options = db.scalar(
            sa.text(
                "SELECT count(*) FROM ("
                " SELECT product_id, version FROM renshe_project_config"
                " GROUP BY product_id, version HAVING count(*) > 1"
                ") duplicate_versions"
            )
        )
        duplicate_projects = db.scalar(
            sa.text(
                "SELECT count(*) FROM ("
                " SELECT plan_id, product_id FROM renshe_batch_project"
                " GROUP BY plan_id, product_id HAVING count(*) > 1"
                ") duplicate_projects"
            )
        )
        if duplicate_options or duplicate_projects:
            raise RuntimeError(
                "多申报路径项目/批次数据不能直接降级为单路径唯一约束，请先核对并拆分数据"
            )
    op.drop_constraint(
        "uq_renshe_batch_project_config", "renshe_batch_project", type_="unique"
    )
    op.create_unique_constraint(
        "uq_renshe_batch_project",
        "renshe_batch_project",
        ["plan_id", "product_id"],
    )
    op.drop_constraint(
        "uq_renshe_project_option", "renshe_project_config", type_="unique"
    )
    op.create_unique_constraint(
        "uq_renshe_project_version",
        "renshe_project_config",
        ["product_id", "version"],
    )
    op.drop_column("renshe_project_config", "option_key")
