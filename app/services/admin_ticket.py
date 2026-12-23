from __future__ import annotations

from sqlalchemy import func, select

from app.adapter.database import get_db_ctx
from app.domain.content.src.index import Ticket
from app.domain.user.src.index import AdminUser, UserProfile
from app.port.exceptions import (
    BusinessException,
    ForbiddenException,
    NotFoundException,
)
from app.schemas.admin_ticket import (
    AdminTicketAssignee,
    AdminTicketBatchStatusResult,
    AdminTicketFilter,
    AdminTicketListItem,
    AdminTicketUpdate,
)
from app.schemas.common import PaginatedData
from app.services.admin_notification import (
    create_ticket_assigned_notification,
    mark_ticket_notifications_read,
)


def _ticket_item(
    ticket: Ticket,
    assignee_name: str | None,
    user_nickname: str | None = None,
) -> AdminTicketListItem:
    return AdminTicketListItem(
        id=ticket.id,
        user_id=ticket.user_id,
        user_nickname=user_nickname,
        teacher_id=ticket.teacher_id,
        assigned_admin_id=ticket.assigned_admin_id,
        assigned_admin_name=assignee_name,
        content=ticket.content,
        status=ticket.status,
        created_at=ticket.created_at,
        updated_at=ticket.updated_at,
    )


class AdminTicketService:

    async def list_tickets(
        self,
        filters: AdminTicketFilter | None,
        page: int,
        page_size: int,
        *,
        assigned_admin_id: int | None = None,
    ) -> PaginatedData[AdminTicketListItem]:
        async with get_db_ctx() as db:
            base = select(Ticket, AdminUser.display_name).outerjoin(
                AdminUser, AdminUser.id == Ticket.assigned_admin_id
            )
            count_base = select(func.count()).select_from(Ticket)
            if filters and filters.status:
                base = base.where(Ticket.status == filters.status)
                count_base = count_base.where(Ticket.status == filters.status)
            if assigned_admin_id is not None:
                base = base.where(Ticket.assigned_admin_id == assigned_admin_id)
                count_base = count_base.where(
                    Ticket.assigned_admin_id == assigned_admin_id
                )
            total = (await db.execute(count_base)).scalar() or 0
            rows = (
                await db.execute(
                    base.order_by(Ticket.id.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            ).all()
            user_ids = {ticket.user_id for ticket, _display_name in rows}
            user_nicknames: dict[int, str | None] = {}
            if user_ids:
                profile_rows = (
                    await db.execute(
                        select(UserProfile.user_id, UserProfile.nickname).where(
                            UserProfile.user_id.in_(user_ids)
                        )
                    )
                ).all()
                user_nicknames = {
                    user_id: nickname for user_id, nickname in profile_rows
                }
            items = [
                _ticket_item(
                    ticket,
                    display_name,
                    user_nicknames.get(ticket.user_id),
                )
                for ticket, display_name in rows
            ]
            return PaginatedData[AdminTicketListItem](
                items=items,
                total=total,
                page=page,
                page_size=page_size,
            )

    async def get_ticket(
        self,
        ticket_id: int,
        *,
        actor_admin_id: int | None = None,
        can_manage: bool = True,
    ) -> AdminTicketListItem:
        async with get_db_ctx() as db:
            ticket = await db.get(Ticket, ticket_id)
            if ticket is None:
                raise NotFoundException("工单")
            if not can_manage and ticket.assigned_admin_id != actor_admin_id:
                raise NotFoundException("工单")
            assignee_name = None
            if ticket.assigned_admin_id is not None:
                assignee = await db.get(AdminUser, ticket.assigned_admin_id)
                assignee_name = assignee.display_name if assignee is not None else None
            user_nickname = await db.scalar(
                select(UserProfile.nickname).where(
                    UserProfile.user_id == ticket.user_id
                )
            )
            return _ticket_item(ticket, assignee_name, user_nickname)

    async def update_ticket(
        self,
        ticket_id: int,
        data: AdminTicketUpdate,
        *,
        actor_admin_id: int | None = None,
        can_manage: bool = True,
    ) -> AdminTicketListItem:
        async with get_db_ctx() as db:
            ticket = await db.get(Ticket, ticket_id)
            if ticket is None:
                raise NotFoundException("工单")
            fields = data.model_dump(exclude_unset=True)
            if not can_manage:
                # 没有 user:list 的管理员只能处理分配给自己的工单，
                # 且不能改处理人。
                if ticket.assigned_admin_id != actor_admin_id:
                    raise NotFoundException("工单")
                if "assigned_admin_id" in fields or "teacher_id" in fields:
                    raise ForbiddenException("缺少权限: user:list")

            if "assigned_admin_id" in fields:
                new_assignee_id = fields.pop("assigned_admin_id")
                new_assignee = None
                if new_assignee_id is not None:
                    new_assignee = await db.get(AdminUser, new_assignee_id)
                    if new_assignee is None or not new_assignee.is_active:
                        raise BusinessException("指定的处理人不存在或已停用")
                previous_assignee_id = ticket.assigned_admin_id
                if new_assignee_id != previous_assignee_id:
                    ticket.assigned_admin_id = new_assignee_id
                    if previous_assignee_id is not None:
                        await mark_ticket_notifications_read(
                            db, ticket.id, admin_id=previous_assignee_id
                        )
                    if new_assignee is not None:
                        await create_ticket_assigned_notification(
                            db, ticket, new_assignee
                        )

            for key, value in fields.items():
                setattr(ticket, key, value)

            if ticket.status == "resolved":
                await mark_ticket_notifications_read(db, ticket.id)

            await db.commit()
            await db.refresh(ticket)
            assignee_name = None
            if ticket.assigned_admin_id is not None:
                assignee = await db.get(AdminUser, ticket.assigned_admin_id)
                assignee_name = assignee.display_name if assignee is not None else None
            user_nickname = await db.scalar(
                select(UserProfile.nickname).where(
                    UserProfile.user_id == ticket.user_id
                )
            )
            return _ticket_item(ticket, assignee_name, user_nickname)

    async def list_assignees(self) -> list[AdminTicketAssignee]:
        async with get_db_ctx() as db:
            admins = (
                await db.execute(
                    select(AdminUser)
                    .where(AdminUser.is_active.is_(True))
                    .order_by(AdminUser.display_name.asc(), AdminUser.id.asc())
                )
            ).scalars().all()
            return [
                AdminTicketAssignee(
                    id=admin.id,
                    display_name=admin.display_name,
                    role=admin.role,
                )
                for admin in admins
            ]

    async def batch_update_status(
        self, ids: list[int], status: str
    ) -> AdminTicketBatchStatusResult:
        """一个事务内批量改状态；不存在或已是目标状态的记录计入 skipped。"""

        unique_ids = list(dict.fromkeys(ids))
        async with get_db_ctx() as db:
            result = await db.execute(select(Ticket).where(Ticket.id.in_(unique_ids)))
            updated = 0
            for ticket in result.scalars().all():
                if ticket.status == status:
                    continue
                ticket.status = status
                updated += 1
                if status == "resolved":
                    await mark_ticket_notifications_read(db, ticket.id)
            await db.commit()
            return AdminTicketBatchStatusResult(
                updated=updated,
                skipped=len(unique_ids) - updated,
            )
