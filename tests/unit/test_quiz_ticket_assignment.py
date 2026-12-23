"""题目反馈自动指派、后台改派与站内通知。"""

import importlib.util
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.adapter.database import Base
from app.domain.community.src.index import QuizQuestion
from app.domain.content.src.index import AdminNotification, Ticket
from app.domain.user.src.index import AdminUser, UserProfile
from app.port.exceptions import (
    BusinessException,
    ForbiddenException,
    NotFoundException,
)
from app.schemas.admin_ticket import AdminTicketUpdate
from app.schemas.ticket import TicketCreateRequest
from app.services import admin_notification as notification_module
from app.services import admin_ticket as admin_ticket_module
from app.services import ticket as ticket_module
from app.services.admin_notification import AdminNotificationService
from app.services.admin_ticket import AdminTicketService
from app.services.ticket import TicketService
from app.utils.ticket_feedback import parse_quiz_feedback_question_id


MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic/versions/tkt001_ticket_admin_assignment.py"
)


def _load_assignment_migration():
    spec = importlib.util.spec_from_file_location("tkt001_migration", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def quiz_feedback(question_id: int = 456, detail: str = "答案有误") -> str:
    return "\n".join([
        "【题目反馈】",
        f"题目ID：{question_id}",
        "题型：单选题",
        "题目：下列选项中正确的是",
        f"说明：{detail}",
        "图片：/api/media/feedback.jpg",
    ])


def admin(admin_id: int, name: str, *, is_active: bool = True) -> AdminUser:
    return AdminUser(
        id=admin_id,
        username=f"admin{admin_id}",
        display_name=name,
        password_hash="not-used-in-test",
        role="quiz_admin",
        is_active=is_active,
    )


def question(question_id: int, creator_id: int) -> QuizQuestion:
    return QuizQuestion(
        id=question_id,
        question_type="single_choice",
        status="draft",
        question_text="下列选项中正确的是",
        normalized_question_text="下列选项中正确的是",
        question_text_hash="a" * 64,
        created_by=creator_id,
        updated_by=creator_id,
        ever_published=False,
        stem_reserved=True,
        lock_version=1,
    )


# AdminUser 的 role CHECK 使用了 PostgreSQL 的 ANY(ARRAY[...]) 语法，
# SQLite 单测无法直接建表；这里用与模型列一致的最小 DDL 建表。
ADMIN_USER_SQLITE_DDL = """
CREATE TABLE admin_user (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    username VARCHAR(64) NOT NULL,
    display_name VARCHAR(64) NOT NULL,
    password_hash VARCHAR(256) NOT NULL,
    role VARCHAR(32) NOT NULL DEFAULT 'quiz_admin',
    permissions JSON,
    is_active BOOLEAN NOT NULL DEFAULT 1,
    must_change_password BOOLEAN NOT NULL DEFAULT 1,
    auth_version INTEGER NOT NULL DEFAULT 1,
    failed_login_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until DATETIME,
    last_login_at DATETIME,
    last_login_ip VARCHAR(45),
    password_changed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""


@pytest.fixture
async def ticket_db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql(ADMIN_USER_SQLITE_DDL)
            await connection.run_sync(
                lambda db: Base.metadata.create_all(db, tables=[
                    Ticket.__table__,
                    AdminNotification.__table__,
                    QuizQuestion.__table__,
                    UserProfile.__table__,
                ])
            )
        factory = async_sessionmaker(engine, expire_on_commit=False)

        @asynccontextmanager
        async def context():
            async with factory() as db:
                yield db

        for module in (ticket_module, admin_ticket_module, notification_module):
            monkeypatch.setattr(module, "get_db_ctx", context)
        yield factory
    finally:
        await engine.dispose()


def test_parse_quiz_feedback_question_id() -> None:
    assert parse_quiz_feedback_question_id(quiz_feedback(456)) == 456
    assert parse_quiz_feedback_question_id("【意见反馈】\n说明：题目ID：456") is None
    assert parse_quiz_feedback_question_id("【题目反馈】\n题目ID：0") is None
    assert parse_quiz_feedback_question_id(None) is None


async def test_question_feedback_assigns_uploader_and_notifies(ticket_db):
    async with ticket_db() as db:
        db.add_all([admin(7, "李老师"), question(456, 7)])
        await db.commit()

    created = await TicketService().create_ticket(
        user_id=100, data=TicketCreateRequest(content=quiz_feedback(456))
    )

    async with ticket_db() as db:
        ticket = await db.get(Ticket, created.id)
        assert ticket.assigned_admin_id == 7
        notifications = (await db.execute(select(AdminNotification))).scalars().all()
        assert len(notifications) == 1
        notification = notifications[0]
        assert notification.admin_id == 7
        assert notification.ticket_id == ticket.id
        assert notification.kind == "ticket_assigned"
        assert notification.read_at is None
        assert "题目 #456" in (notification.content or "")
        assert "/api/media" not in (notification.content or "")


async def test_general_feedback_has_no_assignee(ticket_db):
    created = await TicketService().create_ticket(
        user_id=100, data=TicketCreateRequest(content="【意见反馈】\n说明：页面卡顿")
    )

    async with ticket_db() as db:
        ticket = await db.get(Ticket, created.id)
        assert ticket.assigned_admin_id is None
        assert (await db.execute(select(AdminNotification))).scalars().all() == []


async def test_ticket_views_include_user_nickname(ticket_db):
    async with ticket_db() as db:
        db.add_all([
            admin(7, "李老师"),
            UserProfile(user_id=100, nickname="林安"),
            Ticket(
                id=1,
                user_id=100,
                content="【意见反馈】\n说明：页面卡顿",
                status="waiting_manual",
                assigned_admin_id=7,
            ),
        ])
        await db.commit()

    service = AdminTicketService()
    page = await service.list_tickets(None, 1, 20, assigned_admin_id=7)
    assert page.items[0].user_nickname == "林安"

    detail = await service.get_ticket(1, actor_admin_id=7, can_manage=True)
    assert detail.user_nickname == "林安"

    updated = await service.update_ticket(
        1,
        AdminTicketUpdate(status="processing"),
        actor_admin_id=7,
        can_manage=True,
    )
    assert updated.user_nickname == "林安"


async def test_missing_question_or_disabled_uploader_leaves_unassigned(ticket_db):
    async with ticket_db() as db:
        db.add_all([
            admin(7, "李老师"),
            admin(8, "王老师", is_active=False),
            question(456, 7),
            question(457, 8),
        ])
        await db.commit()

    for question_id in (999, 457):
        created = await TicketService().create_ticket(
            user_id=100,
            data=TicketCreateRequest(content=quiz_feedback(question_id)),
        )
        async with ticket_db() as db:
            ticket = await db.get(Ticket, created.id)
            assert ticket.assigned_admin_id is None
        assert await AdminNotificationService().unread_count(7) == 0
        assert await AdminNotificationService().unread_count(8) == 0


async def test_manager_reassigns_and_notifications_follow_the_ticket(ticket_db):
    async with ticket_db() as db:
        db.add_all([
            admin(7, "李老师"),
            admin(8, "王老师"),
            question(456, 7),
        ])
        await db.commit()

    created = await TicketService().create_ticket(
        user_id=100, data=TicketCreateRequest(content=quiz_feedback(456))
    )
    result = await AdminTicketService().update_ticket(
        created.id, AdminTicketUpdate(assigned_admin_id=8)
    )
    assert result.assigned_admin_id == 8
    assert result.assigned_admin_name == "王老师"

    # 原处理人的未读提醒被关闭，新处理人收到新的未读提醒。
    async with ticket_db() as db:
        rows = (
            await db.execute(
                select(AdminNotification).order_by(AdminNotification.id)
            )
        ).scalars().all()
        assert len(rows) == 2
        assert rows[0].admin_id == 7 and rows[0].read_at is not None
        assert rows[1].admin_id == 8 and rows[1].read_at is None

    # 显式清空处理人：工单回到未分配，且不再产生通知。
    cleared = await AdminTicketService().update_ticket(
        created.id, AdminTicketUpdate(assigned_admin_id=None)
    )
    assert cleared.assigned_admin_id is None
    assert cleared.assigned_admin_name is None
    async with ticket_db() as db:
        assert (
            await db.execute(
                select(AdminNotification).where(AdminNotification.read_at.is_(None))
            )
        ).scalars().all() == []


async def test_reassign_requires_active_admin(ticket_db):
    async with ticket_db() as db:
        db.add_all([admin(7, "李老师"), admin(9, "停用老师", is_active=False)])
        await db.commit()

    created = await TicketService().create_ticket(
        user_id=100, data=TicketCreateRequest(content="【意见反馈】\n说明：页面卡顿")
    )
    for target in (999, 9):
        with pytest.raises(BusinessException):
            await AdminTicketService().update_ticket(
                created.id, AdminTicketUpdate(assigned_admin_id=target)
            )


async def test_assignee_without_user_list_only_touches_own_tickets(ticket_db):
    async with ticket_db() as db:
        db.add_all([admin(7, "李老师"), admin(8, "王老师")])
        db.add_all([
            Ticket(id=1, user_id=100, content="own", status="waiting_manual", assigned_admin_id=7),
            Ticket(id=2, user_id=100, content="other", status="waiting_manual", assigned_admin_id=8),
            Ticket(id=3, user_id=100, content="unassigned", status="waiting_manual"),
        ])
        await db.commit()

    service = AdminTicketService()
    mine = await service.list_tickets(None, 1, 20, assigned_admin_id=7)
    assert [item.id for item in mine.items] == [1]

    # 自己的工单可以改状态。
    updated = await service.update_ticket(
        1,
        AdminTicketUpdate(status="resolved"),
        actor_admin_id=7,
        can_manage=False,
    )
    assert updated.status == "resolved"

    # 别人的/未分配的工单不可见、不可更新，也不暴露存在性。
    for ticket_id in (2, 3):
        with pytest.raises(NotFoundException):
            await service.get_ticket(ticket_id, actor_admin_id=7, can_manage=False)
        with pytest.raises(NotFoundException):
            await service.update_ticket(
                ticket_id,
                AdminTicketUpdate(status="resolved"),
                actor_admin_id=7,
                can_manage=False,
            )

    # 没有 user:list 不能改派。
    with pytest.raises(ForbiddenException):
        await service.update_ticket(
            1,
            AdminTicketUpdate(assigned_admin_id=8),
            actor_admin_id=7,
            can_manage=False,
        )


async def test_resolving_ticket_closes_unread_notifications(ticket_db):
    async with ticket_db() as db:
        db.add_all([admin(7, "李老师"), question(456, 7)])
        await db.commit()

    created = await TicketService().create_ticket(
        user_id=100, data=TicketCreateRequest(content=quiz_feedback(456))
    )
    assert await AdminNotificationService().unread_count(7) == 1
    await AdminTicketService().update_ticket(
        created.id, AdminTicketUpdate(status="resolved")
    )
    assert await AdminNotificationService().unread_count(7) == 0


async def test_notification_list_read_and_ownership(ticket_db):
    async with ticket_db() as db:
        db.add_all([admin(7, "李老师"), admin(8, "王老师")])
        db.add_all([
            Ticket(id=1, user_id=100, content="a", status="waiting_manual"),
            Ticket(id=2, user_id=100, content="b", status="waiting_manual"),
        ])
        await db.commit()
    await AdminTicketService().update_ticket(1, AdminTicketUpdate(assigned_admin_id=7))
    await AdminTicketService().update_ticket(2, AdminTicketUpdate(assigned_admin_id=8))

    service = AdminNotificationService()
    page = await service.list_notifications(7)
    assert page.total == 1
    assert page.items[0].ticket_id == 1
    assert page.items[0].read_at is None

    # 别人的通知既读不到也标不了已读。
    with pytest.raises(NotFoundException):
        await service.mark_read(8, page.items[0].id)

    marked = await service.mark_read(7, page.items[0].id)
    assert marked.read_at is not None
    assert await service.unread_count(7) == 0
    assert (await service.list_notifications(7, unread_only=True)).total == 0

    # 全部已读只影响当前管理员。
    await AdminTicketService().update_ticket(1, AdminTicketUpdate(assigned_admin_id=8))
    assert await service.unread_count(8) == 2
    assert await service.mark_all_read(7) == 0
    assert await service.unread_count(8) == 2


def test_migration_backfills_only_resolvable_open_feedback():
    """存量回填：能按上传人解析的未解决工单自动指派并通知，其余保持未分配。"""

    engine = create_engine("sqlite:///:memory:")
    migration = _load_assignment_migration()
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(ADMIN_USER_SQLITE_DDL)
            Base.metadata.create_all(
                connection,
                tables=[
                    Ticket.__table__,
                    AdminNotification.__table__,
                    QuizQuestion.__table__,
                ],
            )
            connection.execute(
                text(
                    "INSERT INTO admin_user "
                    "(id, username, display_name, password_hash, role, is_active) VALUES "
                    "(7, 'admin7', '李老师', 'x', 'quiz_admin', 1), "
                    "(8, 'admin8', '王老师', 'x', 'quiz_admin', 0)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO quiz_question "
                    "(id, question_type, status, question_text, normalized_question_text, "
                    "question_text_hash, created_by, updated_by) VALUES "
                    "(456, 'single_choice', 'draft', 'q1', 'q1', :h1, 7, 7), "
                    "(457, 'single_choice', 'draft', 'q2', 'q2', :h2, 8, 8)"
                ),
                {"h1": "a" * 64, "h2": "b" * 64},
            )
            connection.execute(
                text(
                    "INSERT INTO ticket "
                    "(id, user_id, teacher_id, assigned_admin_id, content, status) VALUES "
                    "(1, 100, NULL, NULL, :open, 'waiting_manual'), "
                    "(2, 100, NULL, NULL, :disabled_uploader, 'processing'), "
                    "(3, 100, NULL, NULL, :resolved, 'resolved'), "
                    "(4, 100, NULL, NULL, :general, 'waiting_manual'), "
                    "(5, 100, NULL, NULL, :missing_question, 'waiting_manual'), "
                    "(6, 100, 5, NULL, :legacy_assigned, 'waiting_manual'), "
                    "(7, 100, NULL, 8, :already_assigned, 'waiting_manual')"
                ),
                {
                    "open": quiz_feedback(456),
                    "disabled_uploader": quiz_feedback(457),
                    "resolved": quiz_feedback(456),
                    "general": "【意见反馈】\n说明：页面卡顿",
                    "missing_question": quiz_feedback(999),
                    "legacy_assigned": quiz_feedback(456),
                    "already_assigned": quiz_feedback(456),
                },
            )

            assert migration.backfill_ticket_assignments(connection) == 1
            # 幂等：再执行一次不会重复指派/发通知。
            assert migration.backfill_ticket_assignments(connection) == 0

        with engine.connect() as connection:
            assigned = dict(
                connection.execute(
                    text("SELECT id, assigned_admin_id FROM ticket")
                ).fetchall()
            )
            assert assigned == {
                1: 7,
                2: None,
                3: None,
                4: None,
                5: None,
                6: None,
                7: 8,
            }
            notifications = connection.execute(
                text(
                    "SELECT admin_id, kind, title, content, ticket_id, read_at "
                    "FROM admin_notification"
                )
            ).fetchall()
            assert len(notifications) == 1
            admin_id, kind, title, content, ticket_id, read_at = notifications[0]
            assert admin_id == 7
            assert kind == "ticket_assigned"
            assert title == "题目反馈待处理"
            assert "工单 #1" in content and "题目 #456" in content
            assert ticket_id == 1
            assert read_at is None
    finally:
        engine.dispose()
