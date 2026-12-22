"""导入重建同名分类时，自动释放回收站里已空的同名模块/知识点名称。

甲方口径（2026-12-22）：删除原模块后不会再手动去回收站恢复/彻底删除，
发版后应能直接重新上传。因此导入预检不再把「已删除且已空」的同名保留节点
当作硬冲突；确认执行时先把它转墓碑（释放名称）再新建同名节点。
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import BigInteger, event, select
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.adapter.database import Base
from app.domain.community.src.index import (
    QuizAdminAuditLog,
    QuizImportError,
    QuizImportJob,
    QuizKnowledgePoint,
    QuizLibrary,
    QuizModule,
    QuizQuestion,
    QuizQuestionRevision,
)
from app.domain.user.src.index import AdminUser
from app.schemas.admin_quiz_contract import AdminQuizImportQuestion
from app.services.admin_quiz import AdminQuizService
from app.services.recycle_bin import TOMBSTONE_TEXT


@compiles(BigInteger, "sqlite")
def _bigint_as_integer_on_sqlite(_type, _compiler, **_kwargs):
    """让 SQLite 上的 BigInteger 主键走 INTEGER PRIMARY KEY 自增，便于本地单测。"""

    return "INTEGER"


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
async def import_db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    @event.listens_for(engine.sync_engine, "connect")
    def _register_sqlite_functions(dbapi_connection, _connection_record):
        # quiz_library.library_code 的 PG 默认值是数据库函数，SQLite 单测补一个等价实现。
        dbapi_connection.create_function(
            "quiz_library_code", 0, lambda: f"QLB{uuid4().hex[:12].upper()}"
        )

    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql(ADMIN_USER_SQLITE_DDL)
            await connection.run_sync(
                lambda db: Base.metadata.create_all(
                    db,
                    tables=[
                        AdminUser.__table__,
                        QuizLibrary.__table__,
                        QuizModule.__table__,
                        QuizKnowledgePoint.__table__,
                        QuizQuestion.__table__,
                        QuizQuestionRevision.__table__,
                        QuizImportJob.__table__,
                        QuizImportError.__table__,
                        QuizAdminAuditLog.__table__,
                    ],
                )
            )
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def _import_item(category_path=None, text="OSPF 缺省路由发布范围是什么？"):
    return AdminQuizImportQuestion.model_validate(
        {
            "category_path": category_path or [],
            "question_type": "single_choice",
            "question_text": text,
            "options": {"A": "仅区域内", "B": "整个自治系统"},
            "correct_answer": "B",
        }
    )


async def _seed(factory, *, module, point=None):
    now = datetime.now(timezone.utc)
    async with factory() as db:
        if await db.get(AdminUser, 1) is None:
            db.add(
                AdminUser(
                    id=1,
                    username="admin1",
                    display_name="管理员",
                    password_hash="not-used-in-test",
                    role="super_admin",
                    is_active=True,
                )
            )
        library = QuizLibrary(
            name="信息安全管理员题库",
            normalized_name="信息安全管理员题库",
            status="draft",
            v2_enabled=True,
            access_mode="free",
        )
        db.add(library)
        await db.flush()
        if module["status"] == "active":
            module_row = QuizModule(
                library_id=library.id,
                created_by=1,
                updated_by=1,
                **module,
            )
        else:
            module_row = QuizModule(
                library_id=library.id,
                created_by=1,
                updated_by=1,
                disabled_at=now,
                deleted_at=now,
                restore_until=now + timedelta(days=30),
                **module,
            )
        db.add(module_row)
        await db.flush()
        point_row = None
        if point is not None:
            point_row = QuizKnowledgePoint(
                library_id=library.id,
                module_id=module_row.id,
                created_by=1,
                updated_by=1,
                disabled_at=now if point["status"] == "deleted" else None,
                deleted_at=now if point["status"] == "deleted" else None,
                restore_until=(
                    now + timedelta(days=30) if point["status"] == "deleted" else None
                ),
                **point,
            )
            db.add(point_row)
            await db.flush()
        await db.commit()
        return (
            int(library.id),
            int(module_row.id),
            int(point_row.id) if point_row is not None else None,
        )


async def _validate(factory, library_id, rows):
    async with factory() as db:
        return await AdminQuizService()._validate_v2_import_rows(
            db,
            rows,
            [],
            source_type="json",
            job_id=1,
            lock_version=1,
            library_id=library_id,
            lock_content=True,
        )


@pytest.mark.asyncio
async def test_import_recreates_default_module_after_deleted_empty_module(import_db):
    """甲方场景：默认模块「基础题目」被删进回收站（其知识点也已删），直接再上传。"""

    library_id, old_module_id, old_point_id = await _seed(
        import_db,
        module={
            "name": "基础题目",
            "normalized_name": "基础题目",
            "status": "deleted",
            "system_kind": "none",
            "is_import_default": True,
            "name_reserved": True,
            "lock_version": 1,
        },
        point={
            "name": "单选题",
            "normalized_name": "单选题",
            "status": "deleted",
            "system_kind": "none",
            "name_reserved": True,
            "lock_version": 1,
        },
    )
    rows = [(2, _import_item())]

    result = await _validate(import_db, library_id, rows)

    assert result.errors == []
    assert [locator for locator, _, _ in result.valid] == [2]
    assert len(result.missing_errors) == 1
    assert result.missing_errors[0]["error_code"] == "category_missing"
    assert "基础题目" in result.missing_errors[0]["message"]
    assert result.valid[0][2] == ("基础题目", "综合练习")

    async with import_db() as db:
        current = SimpleNamespace(id=1, admin_id=1, library_id=library_id)
        await AdminQuizService()._create_confirmed_v2_content_and_questions(
            db, current=current, valid=result.valid
        )
        await db.commit()

    async with import_db() as db:
        old_module = await db.get(QuizModule, old_module_id)
        assert old_module is not None
        assert old_module.status == "deleted"
        assert old_module.name == TOMBSTONE_TEXT
        assert old_module.name_reserved is False
        assert old_module.restore_until is None

        old_point = await db.get(QuizKnowledgePoint, old_point_id)
        assert old_point is not None
        assert old_point.name_reserved is True  # 不同名知识点不受影响

        new_module = (
            await db.execute(
                select(QuizModule).where(
                    QuizModule.library_id == library_id,
                    QuizModule.status == "active",
                )
            )
        ).scalars().one()
        assert new_module.id != old_module_id
        assert new_module.name == "基础题目"
        assert new_module.is_import_default is True

        new_point = (
            await db.execute(
                select(QuizKnowledgePoint).where(
                    QuizKnowledgePoint.module_id == new_module.id
                )
            )
        ).scalars().one()
        assert new_point.name == "综合练习"

        question = (
            await db.execute(
                select(QuizQuestion).where(QuizQuestion.library_id == library_id)
            )
        ).scalars().one()
        assert question.module_id == new_module.id
        assert question.status == "draft"
        assert question.import_default_ownership is True


@pytest.mark.asyncio
async def test_import_recreates_deleted_empty_knowledge_point(import_db):
    """启用模块下同名已删且已空的知识点：导入直接重建，不要求手动处理回收站。"""

    library_id, module_id, old_point_id = await _seed(
        import_db,
        module={
            "name": "模块A",
            "normalized_name": "模块A",
            "status": "active",
            "system_kind": "none",
            "is_import_default": False,
            "name_reserved": True,
            "lock_version": 1,
        },
        point={
            "name": "知识点A",
            "normalized_name": "知识点A",
            "status": "deleted",
            "system_kind": "none",
            "name_reserved": True,
            "lock_version": 1,
        },
    )
    rows = [(2, _import_item(["模块A", "知识点A"]))]

    result = await _validate(import_db, library_id, rows)
    assert result.errors == []

    async with import_db() as db:
        current = SimpleNamespace(id=1, admin_id=1, library_id=library_id)
        await AdminQuizService()._create_confirmed_v2_content_and_questions(
            db, current=current, valid=result.valid
        )
        await db.commit()

    async with import_db() as db:
        old_point = await db.get(QuizKnowledgePoint, old_point_id)
        assert old_point is not None
        assert old_point.name == TOMBSTONE_TEXT
        assert old_point.name_reserved is False
        assert old_point.restore_until is None

        active_points = (
            await db.execute(
                select(QuizKnowledgePoint).where(
                    QuizKnowledgePoint.module_id == module_id,
                    QuizKnowledgePoint.status == "active",
                )
            )
        ).scalars().all()
        assert [(p.name, p.id != old_point_id) for p in active_points] == [
            ("知识点A", True)
        ]
        question = (
            await db.execute(
                select(QuizQuestion).where(QuizQuestion.library_id == library_id)
            )
        ).scalars().one()
        assert question.module_id == module_id
        assert question.knowledge_point_id == active_points[0].id


@pytest.mark.asyncio
async def test_import_keeps_blocking_deleted_module_that_still_has_content(import_db):
    """回收站模块若还挂着未删除的题目，仍不得自动释放，避免在库题目失去归属。"""

    library_id, old_module_id, _ = await _seed(
        import_db,
        module={
            "name": "基础题目",
            "normalized_name": "基础题目",
            "status": "deleted",
            "system_kind": "none",
            "is_import_default": True,
            "name_reserved": True,
            "lock_version": 1,
        },
    )
    now = datetime.now(timezone.utc)
    async with import_db() as db:
        # 历史脏数据：已删模块下仍有未删除题目（旧删除闸门漏校验留下的形态）
        db.add(
            QuizQuestion(
                library_id=library_id,
                module_id=old_module_id,
                knowledge_point_id=None,
                category_id=None,
                question_type="single_choice",
                status="draft",
                question_text="遗留题目",
                normalized_question_text="遗留题目",
                question_text_hash="a" * 64,
                options={"A": "甲", "B": "乙"},
                correct_answer="A",
                explanation=None,
                image_urls=[],
                option_image_urls=None,
                tags=[],
                ever_published=False,
                stem_reserved=True,
                lock_version=1,
                created_by=1,
                updated_by=1,
            )
        )
        await db.commit()

    result = await _validate(import_db, library_id, [(2, _import_item())])
    assert [item["error_code"] for item in result.errors] == ["category_unavailable"]
    assert "同名模块已删除且仍保留名称" in result.errors[0]["message"]
