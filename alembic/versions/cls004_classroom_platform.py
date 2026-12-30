"""课堂测验支持平台题库组卷。

Revision ID: cls004_classroom_platform
Revises: exam002_booking_changes
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "cls004_classroom_platform"
down_revision: str | Sequence[str] | None = "exam002_booking_changes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "classroom_quiz",
        sa.Column(
            "question_source",
            sa.String(length=16),
            server_default="classroom",
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "ck_classroom_quiz_question_source",
        "classroom_quiz",
        "question_source IN ('classroom', 'platform')",
    )

    op.create_table(
        "classroom_quiz_question",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("quiz_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("library_id", sa.BigInteger(), nullable=True),
        sa.Column("module_id", sa.BigInteger(), nullable=True),
        sa.Column("knowledge_point_id", sa.BigInteger(), nullable=True),
        sa.Column("source_question_id", sa.BigInteger(), nullable=False),
        sa.Column("source_revision_id", sa.BigInteger(), nullable=True),
        sa.Column("question_type", sa.String(length=24), nullable=False),
        sa.Column("question_text", sa.Text(), nullable=False),
        sa.Column("options", sa.JSON(), nullable=True),
        sa.Column("option_image_urls", sa.JSON(), nullable=True),
        sa.Column("correct_answer", sa.JSON(), nullable=True),
        sa.Column("explanation", sa.Text(), nullable=True),
        sa.Column("image_urls", sa.JSON(), nullable=True),
        sa.Column("score", sa.Numeric(precision=6, scale=1), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=True,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=True,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["quiz_id"], ["classroom_quiz.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint(
            "quiz_id", "position", name="uq_classroom_quiz_question_position"
        ),
        sa.UniqueConstraint(
            "quiz_id", "source_question_id", name="uq_classroom_quiz_question_source"
        ),
        sa.CheckConstraint(
            "position >= 1", name="ck_classroom_quiz_question_position"
        ),
        sa.CheckConstraint(
            "question_type IN ('single_choice', 'multiple_choice', "
            "'uncertain_choice', 'judge', 'fill_blank', 'essay', "
            "'matching', 'ordering')",
            name="ck_classroom_quiz_question_type",
        ),
        sa.CheckConstraint(
            "score >= 0 AND score <= 100", name="ck_classroom_quiz_question_score"
        ),
    )
    op.create_index(
        "ix_classroom_quiz_question_quiz_id",
        "classroom_quiz_question",
        ["quiz_id"],
    )

    for column in ("auto_score", "manual_score", "total_score"):
        op.alter_column(
            "classroom_quiz_submission",
            column,
            existing_type=sa.Integer(),
            type_=sa.Numeric(precision=8, scale=2),
            existing_nullable=False,
            existing_server_default="0",
        )


def downgrade() -> None:
    for column in ("auto_score", "manual_score", "total_score"):
        op.alter_column(
            "classroom_quiz_submission",
            column,
            existing_type=sa.Numeric(precision=8, scale=2),
            type_=sa.Integer(),
            existing_nullable=False,
            existing_server_default="0",
            postgresql_using=f"{column}::integer",
        )

    op.drop_index(
        "ix_classroom_quiz_question_quiz_id",
        table_name="classroom_quiz_question",
    )
    op.drop_table("classroom_quiz_question")
    op.drop_constraint(
        "ck_classroom_quiz_question_source",
        "classroom_quiz",
        type_="check",
    )
    op.drop_column("classroom_quiz", "question_source")
