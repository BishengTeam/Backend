"""题目反馈指派的 HTTP 权限边界。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from httpx import ASGITransport, AsyncClient

from app.api.admin import notifications as notifications_api
from app.api.admin import tickets as tickets_api
from app.middleware import auth
from app.middleware.error_handler import app_exception_handler, validation_exception_handler
from app.port.exceptions import AppException
from app.schemas.admin_notification import AdminNotificationItem
from app.schemas.admin_ticket import AdminTicketListItem
from app.schemas.common import PaginatedData


def _principal(*, role: str = "quiz_admin", permissions: list[str] | None = None):
    return SimpleNamespace(
        id=5,
        role=role,
        permissions=permissions,
        is_active=True,
        auth_version=1,
        must_change_password=False,
    )


def _app(principal) -> FastAPI:
    app = FastAPI()
    app.include_router(tickets_api.router, prefix="/admin")
    app.include_router(notifications_api.router, prefix="/admin")
    app.add_exception_handler(AppException, app_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.dependency_overrides[auth.require_normal_admin] = lambda: principal
    return app


def _ticket_item(ticket_id: int = 3) -> AdminTicketListItem:
    return AdminTicketListItem(
        id=ticket_id,
        user_id=100,
        teacher_id=None,
        assigned_admin_id=5,
        assigned_admin_name="李老师",
        content="【题目反馈】\n题目ID：456",
        status="waiting_manual",
        created_at="2026-12-16T10:00:00+08:00",
        updated_at="2026-12-16T10:00:00+08:00",
    )


def _empty_page():
    return PaginatedData[AdminTicketListItem](
        items=[], total=0, page=1, page_size=20
    )


async def _client(app: FastAPI):
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_mine_route_is_available_without_user_list(monkeypatch):
    service = AsyncMock()
    service.list_tickets.return_value = _empty_page()
    monkeypatch.setattr(tickets_api, "AdminTicketService", lambda: service)
    app = _app(_principal(role="quiz_admin", permissions=None))

    async with await _client(app) as client:
        response = await client.get("/admin/tickets/mine")

    assert response.status_code == 200
    service.list_tickets.assert_awaited_once()
    assert service.list_tickets.await_args.kwargs["assigned_admin_id"] == 5


async def test_assignee_list_requires_user_list(monkeypatch):
    service = AsyncMock()
    monkeypatch.setattr(tickets_api, "AdminTicketService", lambda: service)
    app = _app(_principal(role="quiz_admin", permissions=None))

    async with await _client(app) as client:
        response = await client.get("/admin/tickets/assignees")

    assert response.status_code == 403
    service.list_assignees.assert_not_awaited()


async def test_update_passes_manage_flag_from_user_list(monkeypatch):
    service = AsyncMock()
    service.update_ticket.return_value = _ticket_item()
    monkeypatch.setattr(tickets_api, "AdminTicketService", lambda: service)

    non_manager_app = _app(_principal(role="quiz_admin", permissions=None))
    async with await _client(non_manager_app) as client:
        response = await client.put(
            "/admin/tickets/3", json={"assigned_admin_id": 8}
        )
    assert response.status_code == 200
    assert service.update_ticket.await_args.kwargs == {
        "actor_admin_id": 5,
        "can_manage": False,
    }

    manager_app = _app(_principal(role="cert_admin", permissions=["user:list"]))
    async with await _client(manager_app) as client:
        response = await client.put(
            "/admin/tickets/3", json={"assigned_admin_id": 8}
        )
    assert response.status_code == 200
    assert service.update_ticket.await_args.kwargs == {
        "actor_admin_id": 5,
        "can_manage": True,
    }


async def test_ticket_detail_passes_manage_flag(monkeypatch):
    service = AsyncMock()
    service.get_ticket.return_value = _ticket_item()
    monkeypatch.setattr(tickets_api, "AdminTicketService", lambda: service)
    app = _app(_principal(role="quiz_admin", permissions=None))

    async with await _client(app) as client:
        response = await client.get("/admin/tickets/3")

    assert response.status_code == 200
    assert service.get_ticket.await_args.kwargs == {
        "actor_admin_id": 5,
        "can_manage": False,
    }


async def test_any_admin_can_read_own_notifications(monkeypatch):
    service = AsyncMock()
    service.unread_count.return_value = 2
    monkeypatch.setattr(notifications_api, "AdminNotificationService", lambda: service)
    app = _app(_principal(role="teacher", permissions=None))

    async with await _client(app) as client:
        response = await client.get("/admin/notifications/unread-count")

    assert response.status_code == 200
    assert response.json()["data"] == {"count": 2}
    service.unread_count.assert_awaited_once_with(5)


async def test_mark_read_passes_current_admin_id(monkeypatch):
    service = AsyncMock()
    service.mark_read.return_value = AdminNotificationItem(
        id=9,
        kind="ticket_assigned",
        title="题目反馈待处理",
        content="工单 #3（题目 #456）",
        ticket_id=3,
        read_at="2026-12-16T10:00:00+08:00",
        created_at="2026-12-16T09:00:00+08:00",
    )
    monkeypatch.setattr(notifications_api, "AdminNotificationService", lambda: service)
    app = _app(_principal(role="teacher", permissions=None))

    async with await _client(app) as client:
        response = await client.post("/admin/notifications/9/read")

    assert response.status_code == 200
    service.mark_read.assert_awaited_once_with(5, 9)
