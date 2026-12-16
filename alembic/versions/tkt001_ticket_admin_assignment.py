"""ticket assignment to admin and admin notifications

题目反馈按题目上传人指派处理人；后台新增管理员站内通知。
迁移同时回填存量未解决的题目反馈工单：题目与上传人仍可解析的自动指派并通知，
其余保持未分配，等待管理员手动指配。

Revision ID: tkt001_ticket_assignment
Revises: cp024_cert_exchange_competition
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

from app.utils.ticket_feedback import (
    parse_quiz_feedback_question_id,
    ticket_summary,
)


revision: str = "tkt001_ticket_assignment"
down_revision: str | Sequence[str] = "cp024_cert_exchange_competition"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


QUIZ_FEEDBACK_TITLE = "题目反馈待处理"
TICKET_ASSIGNED_KIND = "ticket_assigned"


def backfill_ticket_assignments(bind) -> int:
    """按题目上传人回填存量未解决题目反馈工单，并生成未读通知。

    只处理 assigned_admin_id 与旧 teacher_id 均为空的未解决工单；
    题目不存在、上传人已停用或协议无法解析的工单保持未分配。
    返回成功回填的工单数。
    """

    rows = bind.execute(
        sa.text(
            "SELECT id, content FROM ticket "
            "WHERE assigned_admin_id IS NULL "
            "AND teacher_id IS NULL "
            "AND status <> 'resolved' "
            "AND content IS NOT NULL "
            "AND content LIKE :marker "
            "ORDER BY id"
        ),
        {"marker": "%【题目反馈】%"},
    ).fetchall()
    backfilled = 0
    for ticket_id, content in rows:
        question_id = parse_quiz_feedback_question_id(content)
        if question_id is None:
            continue
        creator_id = bind.execute(
            sa.text(
                "SELECT q.created_by FROM quiz_question q "
                "JOIN admin_user a ON a.id = q.created_by "
                "WHERE q.id = :question_id AND a.is_active = :active"
            ),
            {"question_id": question_id, "active": True},
        ).scalar()
        if creator_id is None:
            continue
        result = bind.execute(
            sa.text(
                "UPDATE ticket SET assigned_admin_id = :admin_id, "
                "updated_at = CURRENT_TIMESTAMP "
                "WHERE id = :ticket_id AND assigned_admin_id IS NULL"
            ),
            {"admin_id": creator_id, "ticket_id": ticket_id},
        )
        if result.rowcount == 0:
            continue
        backfilled += 1
        content_text = f"工单 #{ticket_id}（题目 #{question_id}）"
        summary = ticket_summary(content)
        if summary:
            content_text = f"{content_text}：{summary}"
        bind.execute(
            sa.text(
                "INSERT INTO admin_notification "
                "(admin_id, kind, title, content, ticket_id) "
                "VALUES (:admin_id, :kind, :title, :content, :ticket_id)"
            ),
            {
                "admin_id": creator_id,
                "kind": TICKET_ASSIGNED_KIND,
                "title": QUIZ_FEEDBACK_TITLE,
                "content": content_text[:500],
                "ticket_id": ticket_id,
            },
        )
    return backfilled


def upgrade() -> None:
    op.add_column(
        "ticket",
        sa.Column(
            "assigned_admin_id",
            sa.Integer(),
            sa.ForeignKey("admin_user.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_ticket_assigned_admin_id", "ticket", ["assigned_admin_id"]
    )

    op.create_table(
        "admin_notification",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column(
            "admin_id",
            sa.Integer(),
            sa.ForeignKey("admin_user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=128), nullable=False),
        sa.Column("content", sa.Text(), nullable=True),
        sa.Column(
            "ticket_id",
            sa.Integer(),
            sa.ForeignKey("ticket.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_admin_notification_admin_id",
        "admin_notification",
        ["admin_id"],
    )
    op.create_index(
        "ix_admin_notification_ticket_id",
        "admin_notification",
        ["ticket_id"],
    )
    if op.get_context().as_sql:
        # 离线 SQL 无法读取存量数据，回填只在在线升级时执行。
        return
    backfill_ticket_assignments(op.get_bind())


def downgrade() -> None:
    op.drop_index("ix_admin_notification_ticket_id", table_name="admin_notification")
    op.drop_index("ix_admin_notification_admin_id", table_name="admin_notification")
    op.drop_table("admin_notification")

    op.drop_index("ix_ticket_assigned_admin_id", table_name="ticket")
    op.drop_column("ticket", "assigned_admin_id")
