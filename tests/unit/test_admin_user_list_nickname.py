from contextlib import asynccontextmanager

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.adapter.database import Base
from app.domain.user.src.index import User, UserProfile, UserRealname, UserStudent
from app.services import admin_user as admin_user_module
from app.services.admin_user import AdminUserService


@pytest.fixture
async def user_db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(
                lambda db: Base.metadata.create_all(
                    db,
                    tables=[
                        User.__table__,
                        UserProfile.__table__,
                        UserRealname.__table__,
                        UserStudent.__table__,
                    ],
                )
            )
        factory = async_sessionmaker(engine, expire_on_commit=False)

        @asynccontextmanager
        async def context():
            async with factory() as db:
                yield db

        monkeypatch.setattr(admin_user_module, "get_db_ctx", context)
        yield factory
    finally:
        await engine.dispose()


async def test_list_users_includes_nickname(user_db):
    async with user_db() as db:
        user = User(openid="nickname-openid", phone="13800000000")
        db.add(user)
        await db.flush()
        db.add(UserProfile(user_id=user.id, nickname="林安"))
        await db.commit()

    page = await AdminUserService().list_users(None, 1, 20)

    assert page.total == 1
    assert page.items[0].nickname == "林安"
