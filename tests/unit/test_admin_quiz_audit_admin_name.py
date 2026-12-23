from contextlib import asynccontextmanager

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.adapter.database import Base
from app.domain.community.src.index import QuizAdminAuditLog
from app.domain.user.src.index import AdminUser
from app.schemas.admin_quiz_contract import AdminQuizAuditQuery
from app.services.admin_quiz import AdminQuizService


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
async def audit_db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql(ADMIN_USER_SQLITE_DDL)
            await connection.run_sync(
                lambda db: Base.metadata.create_all(
                    db, tables=[QuizAdminAuditLog.__table__]
                )
            )
        factory = async_sessionmaker(engine, expire_on_commit=False)

        @asynccontextmanager
        async def context():
            async with factory() as db:
                yield db

        monkeypatch.setattr("app.services.admin_quiz.get_db_ctx", context)
        yield factory
    finally:
        await engine.dispose()


async def test_audit_logs_return_admin_display_name(audit_db) -> None:
    async with audit_db() as db:
        db.add(
            AdminUser(
                id=7,
                username="audit_admin",
                display_name="审计管理员",
                password_hash="not-used-in-test",
                role="quiz_admin",
            )
        )
        db.add_all(
            [
                QuizAdminAuditLog(
                    id=1,
                    actor_type="admin",
                    admin_id=7,
                    action="question.update",
                    object_type="question",
                    object_id=101,
                    result="succeeded",
                ),
                QuizAdminAuditLog(
                    id=2,
                    actor_type="system",
                    admin_id=None,
                    action="import.cleanup",
                    object_type="import_job",
                    object_id=9,
                    result="succeeded",
                ),
            ]
        )
        await db.commit()

    page = await AdminQuizService().list_audit_logs(AdminQuizAuditQuery())
    items = {item.id: item for item in page.items}

    assert items[1].admin_id == 7
    assert items[1].admin_name == "审计管理员"
    assert items[2].admin_id is None
    assert items[2].admin_name is None
