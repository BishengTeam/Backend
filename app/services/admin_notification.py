from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select, update

from app.adapter.database import get_db_ctx
from app.domain.content.src.index import AdminNotification, Ticket
from app.domain.user.src.index import AdminUser
from app.port.exceptions import NotFoundException
from app.schemas.admin_notification import AdminNotificationItem
from app.schemas.common import PaginatedData
from app.utils.ticket_feedback import parse_quiz_feedback_question_id, ticket_summary

TICKET_ASSIGNED_KIND = "ticket_assigned"


async def create_ticket_assigned_notification(
    db, ticket: Ticket, assignee: AdminUser
) -> AdminNotification:
    """为工单处理人写一条未读站内通知（调用方负责提交事务）。"""

    question_id = parse_quiz_feedback_question_id(ticket.content)
    summary = ticket_summary(ticket.content)
    if question_id is not None:
        title = "题目反馈待处理"
        content = f"工单 #{ticket.id}（题目 #{question_id}）"
    else:
        title = "客服工单待处理"
        content = f"工单 #{ticket.id}"
    if summary:
        content = f"{content}：{summary}"
    notification = AdminNotification(
        admin_id=assignee.id,
        kind=TICKET_ASSIGNED_KIND,
        title=title,
        content=content[:500],
        ticket_id=ticket.id,
    )
    db.add(notification)
    return notification


async def mark_ticket_notifications_read(
    db, ticket_id: int, *, admin_id: int | None = None
) -> None:
    """关闭该工单下未读的指派提醒；admin_id 为空时覆盖所有历史处理人。"""

    stmt = update(AdminNotification).where(
        AdminNotification.ticket_id == ticket_id,
        AdminNotification.read_at.is_(None),
    )
    if admin_id is not None:
        stmt = stmt.where(AdminNotification.admin_id == admin_id)
    await db.execute(stmt.values(read_at=datetime.now(timezone.utc)))


class AdminNotificationService:
    async def list_notifications(
        self,
        admin_id: int,
        *,
        unread_only: bool = False,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedData[AdminNotificationItem]:
        async with get_db_ctx() as db:
            conditions = [AdminNotification.admin_id == admin_id]
            if unread_only:
                conditions.append(AdminNotification.read_at.is_(None))
            total = (
                await db.execute(
                    select(func.count())
                    .select_from(AdminNotification)
                    .where(*conditions)
                )
            ).scalar() or 0
            rows = (
                await db.execute(
                    select(AdminNotification)
                    .where(*conditions)
                    .order_by(AdminNotification.id.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            ).scalars().all()
            return PaginatedData[AdminNotificationItem](
                items=[AdminNotificationItem.model_validate(row) for row in rows],
                total=total,
                page=page,
                page_size=page_size,
            )

    async def unread_count(self, admin_id: int) -> int:
        async with get_db_ctx() as db:
            return (
                await db.execute(
                    select(func.count())
                    .select_from(AdminNotification)
                    .where(
                        AdminNotification.admin_id == admin_id,
                        AdminNotification.read_at.is_(None),
                    )
                )
            ).scalar() or 0

    async def mark_read(
        self, admin_id: int, notification_id: int
    ) -> AdminNotificationItem:
        async with get_db_ctx() as db:
            notification = await db.get(AdminNotification, notification_id)
            if notification is None or notification.admin_id != admin_id:
                raise NotFoundException("通知")
            if notification.read_at is None:
                notification.read_at = datetime.now(timezone.utc)
                await db.commit()
                await db.refresh(notification)
            return AdminNotificationItem.model_validate(notification)

    async def mark_all_read(self, admin_id: int) -> int:
        async with get_db_ctx() as db:
            result = await db.execute(
                update(AdminNotification)
                .where(
                    AdminNotification.admin_id == admin_id,
                    AdminNotification.read_at.is_(None),
                )
                .values(read_at=datetime.now(timezone.utc))
            )
            await db.commit()
            return int(result.rowcount or 0)
