"""课堂测验调用平台题库：选题范围、快照、作答与批改回归。"""

from datetime import datetime, timezone
from contextlib import asynccontextmanager
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import BigInteger, event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.adapter.database import Base
from app.domain.classroom.src.index import (
    Classroom,
    ClassroomMember,
    ClassroomQuestion,
    ClassroomQuiz,
    ClassroomQuizAttachment,
    ClassroomQuizQuestion,
    ClassroomQuizSubmission,
)
from app.domain.community.src.index import (
    QuizKnowledgePoint,
    QuizLibrary,
    QuizModule,
    QuizQuestion,
    QuizQuestionRevision,
)
from app.domain.user.src.index import AdminUser, User
from app.port.exceptions import ValidationException
from app.schemas.classroom import ClassroomSubmissionReview
from app.schemas.classroom import ClassroomQuizCreate
from app.services import classroom as classroom_service
from app.services import classroom_admin as classroom_admin_service
from app.services import classroom_platform_bank
from app.services.classroom import ClassroomService
from app.services.classroom_admin import ClassroomAdminService
from app.services.classroom_admin import _platform_answer_ratio
from app.services.classroom_platform_bank import (
    ClassroomPlatformBankService,
    platform_snapshot_fields,
)


@compiles(BigInteger, "sqlite")
def _bigint_as_integer_on_sqlite(_type, _compiler, **_kwargs):
    return "INTEGER"


ADMIN_USER_SQLITE_DDL = """
CREATE TABLE admin_user (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    username VARCHAR(64) NOT NULL,
    display_name VARCHAR(64) NOT NULL,
    password_hash VARCHAR(256) NOT NULL,
    role VARCHAR(32) NOT NULL DEFAULT 'teacher',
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


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _sqlite_factory(tables, *, admin_ddl=True):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    @event.listens_for(engine.sync_engine, "connect")
    def _register_sqlite_functions(dbapi_connection, _connection_record):
        dbapi_connection.create_function(
            "quiz_library_code", 0, lambda: f"QLB{uuid4().hex[:12].upper()}"
        )

    async with engine.begin() as connection:
        if admin_ddl:
            await connection.exec_driver_sql(ADMIN_USER_SQLITE_DDL)
        await connection.run_sync(
            lambda db: Base.metadata.create_all(db, tables=tables)
        )
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _seed_bank(factory):
    now = _now()
    async with factory() as db:
        library = QuizLibrary(
            name="课堂可用题库",
            normalized_name="课堂可用题库",
            status="published",
            published_at=now,
            v2_enabled=True,
            access_mode="free",
        )
        draft_library = QuizLibrary(
            name="草稿题库",
            normalized_name="草稿题库",
            status="draft",
            v2_enabled=True,
            access_mode="free",
        )
        db.add_all([library, draft_library])
        await db.flush()
        module = QuizModule(
            library_id=library.id,
            name="模块一",
            normalized_name="模块一",
            status="active",
            created_by=1,
            updated_by=1,
        )
        db.add(module)
        await db.flush()
        point = QuizKnowledgePoint(
            library_id=library.id,
            module_id=module.id,
            name="知识点一",
            normalized_name="知识点一",
            status="active",
            created_by=1,
            updated_by=1,
        )
        db.add(point)
        await db.flush()
        published = QuizQuestion(
            library_id=library.id,
            module_id=module.id,
            knowledge_point_id=point.id,
            question_type="single_choice",
            status="published",
            question_text="下列哪项是正确答案？",
            normalized_question_text="下列哪项是正确答案？",
            question_text_hash="a" * 64,
            options={"A": "正确选项", "B": "错误选项"},
            correct_answer="A",
            score=Decimal("2.5"),
            ever_published=True,
            published_at=now,
            created_by=1,
            updated_by=1,
        )
        draft = QuizQuestion(
            library_id=library.id,
            module_id=module.id,
            question_type="single_choice",
            status="draft",
            question_text="草稿题",
            normalized_question_text="草稿题",
            question_text_hash="b" * 64,
            options={"A": "A", "B": "B"},
            correct_answer="A",
            score=Decimal("2.0"),
            ever_published=False,
            created_by=1,
            updated_by=1,
        )
        db.add_all([published, draft])
        await db.flush()
        revision = QuizQuestionRevision(
            question_id=published.id,
            revision_no=1,
            status="published",
            question_type="single_choice",
            question_text="下列哪项是正确答案？",
            normalized_question_text="下列哪项是正确答案？",
            question_text_hash="a" * 64,
            options={"A": "正确选项", "B": "错误选项"},
            correct_answer="A",
            published_at=now,
            created_by=1,
        )
        db.add(revision)
        await db.flush()
        published.current_revision_id = revision.id
        await db.commit()
        return {
            "published": published,
            "draft": draft,
            "library": library,
            "draft_library": draft_library,
            "module": module,
            "point": point,
            "revision": revision,
        }


@pytest.mark.asyncio
async def test_platform_bank_only_exposes_published_questions(monkeypatch):
    engine, factory = await _sqlite_factory(
        [
            AdminUser.__table__,
            QuizLibrary.__table__,
            QuizModule.__table__,
            QuizKnowledgePoint.__table__,
            QuizQuestion.__table__,
            QuizQuestionRevision.__table__,
        ]
    )
    try:
        seeded = await _seed_bank(factory)

        @asynccontextmanager
        async def get_db_ctx():
            async with factory() as db:
                yield db

        monkeypatch.setattr(classroom_platform_bank, "get_db_ctx", get_db_ctx)
        service = ClassroomPlatformBankService()

        libraries = await service.list_libraries()
        assert libraries == [
            {"id": seeded["library"].id, "name": "课堂可用题库", "question_count": 1}
        ]
        tree = await service.get_content_tree(seeded["library"].id)
        assert [item["name"] for item in tree["modules"]] == ["模块一"]
        assert [item["name"] for item in tree["knowledge_points"]] == ["知识点一"]

        page = await service.list_questions(library_id=seeded["library"].id)
        assert page["total"] == 1
        assert page["items"][0]["id"] == seeded["published"].id
        assert page["items"][0]["score"] == 2.5

        async with factory() as db:
            selected = await service.load_selected_for_snapshot(
                db, [seeded["published"].id]
            )
            assert selected[0][0].id == seeded["published"].id
            fields = platform_snapshot_fields(*selected[0])
            assert fields["correct_answer"] == "A"
            assert fields["score"] == Decimal("2.5")
            with pytest.raises(ValidationException):
                await service.load_selected_for_snapshot(
                    db, [seeded["published"].id, seeded["draft"].id]
                )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_platform_quiz_snapshot_submit_and_review(monkeypatch):
    engine, factory = await _sqlite_factory(
        [
            AdminUser.__table__,
            User.__table__,
            Classroom.__table__,
            ClassroomMember.__table__,
            ClassroomQuestion.__table__,
            ClassroomQuiz.__table__,
            ClassroomQuizQuestion.__table__,
            ClassroomQuizSubmission.__table__,
            ClassroomQuizAttachment.__table__,
        ]
    )
    try:
        now = datetime.now()
        async with factory() as db:
            db.add_all(
                [
                    Classroom(
                        id=1,
                        name="平台组卷课堂",
                        teacher_admin_id=1,
                        status="active",
                    ),
                    ClassroomMember(
                        classroom_id=1,
                        user_id=9,
                        real_name_snapshot="张三",
                    ),
                    ClassroomQuiz(
                        id=1,
                        classroom_id=1,
                        title="平台题库测验",
                        duration_minutes=20,
                        question_source="platform",
                        question_ids=[],
                        status="ongoing",
                        started_at=now,
                    ),
                ]
            )
            await db.flush()
            rows = [
                ClassroomQuizQuestion(
                    quiz_id=1,
                    position=1,
                    source_question_id=101,
                    question_type="single_choice",
                    question_text="单选题",
                    options={"A": "正确", "B": "错误"},
                    option_image_urls={},
                    correct_answer="A",
                    explanation="",
                    image_urls=[],
                    score=Decimal("2.0"),
                ),
                ClassroomQuizQuestion(
                    quiz_id=1,
                    position=2,
                    source_question_id=102,
                    question_type="fill_blank",
                    question_text="第一空____，第二空____",
                    options={},
                    option_image_urls={},
                    correct_answer=[["甲", "A"], ["乙", "B"]],
                    explanation="",
                    image_urls=[],
                    score=Decimal("2.0"),
                ),
                ClassroomQuizQuestion(
                    quiz_id=1,
                    position=3,
                    source_question_id=103,
                    question_type="essay",
                    question_text="简答题",
                    options={},
                    option_image_urls={},
                    correct_answer="参考答案",
                    explanation="",
                    image_urls=[],
                    score=Decimal("3.0"),
                ),
            ]
            db.add_all(rows)
            await db.flush()
            quiz = await db.get(ClassroomQuiz, 1)
            quiz.question_ids = [row.id for row in rows]
            await db.commit()
            qids = [row.id for row in rows]

        @asynccontextmanager
        async def get_db_ctx():
            async with factory() as db:
                yield db

        monkeypatch.setattr(classroom_service, "get_db_ctx", get_db_ctx)
        monkeypatch.setattr(classroom_admin_service, "get_db_ctx", get_db_ctx)
        monkeypatch.setattr(classroom_service, "_now", lambda: datetime.now())
        monkeypatch.setattr(classroom_admin_service, "_now", lambda: datetime.now())

        student_service = ClassroomService()
        paper = await student_service.quiz_paper(9, 1)
        assert paper["question_source"] == "platform"
        assert "correct_answer" not in paper["questions"][0]
        assert paper["questions"][1]["blank_count"] == 2

        await student_service.submit_quiz(
            9,
            1,
            {
                str(qids[0]): "A",
                str(qids[1]): ["甲", ""],
                str(qids[2]): "我的回答",
            },
        )
        async with factory() as db:
            submission = await db.get(ClassroomQuizSubmission, 1)
            assert submission is not None
            assert submission.status == "pending_review"
            assert submission.answers[str(qids[1])] == ["甲", ""]
            assert submission.auto_score == Decimal("3.00")

        admin_service = ClassroomAdminService()
        grading = await admin_service.list_submissions(1, 1, teacher_admin_id=None)
        assert grading["question_source"] == "platform"
        assert grading["questions"][0]["correct_answer"] == "A"
        assert grading["submissions"][0]["auto_score"] == 3.0

        await admin_service.review_submission(
            1,
            1,
            1,
            None,
            ClassroomSubmissionReview(
                manual_scores={str(qids[2]): Decimal("2.5")},
                approve=True,
            ),
        )
        async with factory() as db:
            submission = await db.get(ClassroomQuizSubmission, 1)
            assert submission.status == "approved"
            assert submission.manual_score == Decimal("2.50")
            assert submission.total_score == Decimal("5.50")

        result = await student_service.quiz_result(9, 1)
        assert result["total_score"] == 5.5
        detail = await student_service.quiz_submission_detail(9, 1)
        assert detail["question_source"] == "platform"
        assert detail["total_score"] == 5.5
        assert detail["questions"][0]["question_type"] == "single_choice"
        assert detail["answers"][str(qids[2])] == "我的回答"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_create_quiz_snapshots_selected_platform_questions(monkeypatch):
    engine, factory = await _sqlite_factory(
        [
            AdminUser.__table__,
            QuizLibrary.__table__,
            QuizModule.__table__,
            QuizKnowledgePoint.__table__,
            QuizQuestion.__table__,
            QuizQuestionRevision.__table__,
            Classroom.__table__,
            ClassroomQuestion.__table__,
            ClassroomQuiz.__table__,
            ClassroomQuizQuestion.__table__,
        ]
    )
    try:
        seeded = await _seed_bank(factory)
        async with factory() as db:
            db.add(
                Classroom(
                    id=1,
                    name="平台组卷课堂",
                    teacher_admin_id=1,
                    status="active",
                )
            )
            await db.commit()

        @asynccontextmanager
        async def get_db_ctx():
            async with factory() as db:
                yield db

        monkeypatch.setattr(classroom_platform_bank, "get_db_ctx", get_db_ctx)
        monkeypatch.setattr(classroom_admin_service, "get_db_ctx", get_db_ctx)
        monkeypatch.setattr(classroom_admin_service, "_now", lambda: datetime.now())

        result = await ClassroomAdminService().create_quiz(
            1,
            None,
            ClassroomQuizCreate(
                title="平台题库测验",
                duration_minutes=20,
                question_source="platform",
                question_ids=[seeded["published"].id],
            ),
        )
        assert result["question_source"] == "platform"
        async with factory() as db:
            quiz = await db.get(ClassroomQuiz, result["id"])
            assert quiz.question_source == "platform"
            snapshot = await db.get(ClassroomQuizQuestion, quiz.question_ids[0])
            assert snapshot.source_question_id == seeded["published"].id
            assert snapshot.source_revision_id == seeded["revision"].id
            assert snapshot.question_text == "下列哪项是正确答案？"
            assert snapshot.correct_answer == "A"
            assert snapshot.score == Decimal("2.5")
            assert snapshot.library_id == seeded["library"].id
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    ("question_type", "options", "correct", "answer", "expected"),
    [
        ("single_choice", {"A": "甲", "B": "乙"}, "A", "A", Decimal("1")),
        (
            "multiple_choice",
            {"A": "甲", "B": "乙", "C": "丙"},
            ["A", "C"],
            ["C", "A"],
            Decimal("1"),
        ),
        (
            "uncertain_choice",
            {"A": "甲", "B": "乙"},
            ["A"],
            ["A", "B"],
            Decimal("0"),
        ),
        ("judge", {"A": "正确", "B": "错误"}, "A", "A", Decimal("1")),
        (
            "fill_blank",
            {},
            [["甲", "A"], ["乙"]],
            ["甲", "乙"],
            Decimal("1"),
        ),
        (
            "fill_blank",
            {},
            [["甲", "A"], ["乙"]],
            ["甲", "错误"],
            Decimal("0.5"),
        ),
        ("essay", {}, "参考答案", "我的回答", Decimal("0")),
        (
            "matching",
            {"A": "左一", "B": "左二"},
            ["右一", "右二"],
            ["右一", "右二"],
            Decimal("1"),
        ),
        (
            "ordering",
            {"A": "一", "B": "二", "C": "三"},
            ["三", "一", "二"],
            ["三", "一", "二"],
            Decimal("1"),
        ),
    ],
)
def test_platform_answer_ratio_supports_all_question_types(
    question_type, options, correct, answer, expected
):
    row = ClassroomQuizQuestion(
        question_type=question_type,
        question_text="题干",
        options=options,
        correct_answer=correct,
        score=Decimal("2.0"),
    )
    assert _platform_answer_ratio(row, answer) == expected

    if question_type != "essay":
        with pytest.raises(ValidationException):
            _platform_answer_ratio(row, {"invalid": True})
