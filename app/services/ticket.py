from __future__ import annotations

from sqlalchemy import func, select

from app.adapter.database import get_db_ctx
from app.domain.community.src.index import QuizQuestion
from app.port.exceptions import NotFoundException
from app.domain.content.src.index import Ticket
from app.domain.user.src.index import AdminUser
from app.schemas.common import PaginatedData
from app.schemas.ticket import TicketCreateRequest, TicketDetail, TicketListItem
from app.services.admin_notification import create_ticket_assigned_notification
from app.utils.ticket_feedback import parse_quiz_feedback_question_id


class TicketService:
    @staticmethod
    async def _resolve_feedback_assignee(db, content: str | None) -> AdminUser | None:
        """题目反馈按题目上传人（quiz_question.created_by）定位处理人。

        题目不存在或上传人已停用时返回 None，工单留在后台未分配池。
        """

        question_id = parse_quiz_feedback_question_id(content)
        if question_id is None:
            return None
        question = await db.get(QuizQuestion, question_id)
        if question is None:
            return None
        admin = await db.get(AdminUser, question.created_by)
        if admin is None or not admin.is_active:
            return None
        return admin

    async def create_ticket(self, user_id: int, data: TicketCreateRequest) -> TicketListItem:
        ticket = Ticket(
            user_id=user_id,
            content=data.content,
            status="waiting_manual",
        )
        async with get_db_ctx() as db:
            db.add(ticket)
            await db.flush()
            assignee = await self._resolve_feedback_assignee(db, data.content)
            if assignee is not None:
                ticket.assigned_admin_id = assignee.id
                await create_ticket_assigned_notification(db, ticket, assignee)
            await db.commit()
            await db.refresh(ticket)
        return TicketListItem.model_validate(ticket)

    async def list_tickets(
        self, user_id: int, *, page: int = 1, page_size: int = 20
    ) -> PaginatedData[TicketListItem]:
        async with get_db_ctx() as db:
            stmt = select(Ticket).where(Ticket.user_id == user_id)
            total = (
                await db.execute(select(func.count()).select_from(stmt.subquery()))
            ).scalar() or 0
            tickets = (
                await db.execute(
                    stmt.order_by(Ticket.created_at.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            ).scalars().all()

        items = [TicketListItem.model_validate(t) for t in tickets]
        return PaginatedData[TicketListItem](
            items=items,
            total=total,
            page=page,
            page_size=page_size,
        )

    async def get_ticket(self, user_id: int, ticket_id: int) -> TicketDetail:
        async with get_db_ctx() as db:
            ticket = (
                await db.execute(select(Ticket).where(Ticket.id == ticket_id))
            ).scalar_one_or_none()
            if ticket is None:
                raise NotFoundException("工单")
            if ticket.user_id != user_id:
                raise NotFoundException("工单")
        return TicketDetail.model_validate(ticket)
