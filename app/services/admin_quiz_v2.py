"""Admin operations for the fixed quiz-library V2 hierarchy.

The service intentionally coexists with ``AdminQuizService`` during the
one-week compatibility window. V2 writes never create recursive categories;
legacy routes remain adapters until the cutover is complete.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

import io
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError

from app.services.quiz_question_pool import practice_count_breakdown, practice_pool
from app.adapter.database import get_db_ctx
from app.services.quiz_image_upload import sign_quiz_media_map, sign_quiz_media_urls
from app.adapter.logging import client_ip_var, request_id_var
from app.policy.quiz_scope import (
    QuizLibraryScope,
    current_quiz_library_scope,
    ensure_library_in_scope,
    library_scope_clause,
    scope_allows,
)
from app.domain.community.src.index import (
    QuizAdminAuditLog,
    QuizKnowledgePoint,
    QuizCourseLibraryBinding,
    QuizLegacyMigrationMap,
    QuizLibrary,
    QuizMigrationIssue,
    QuizModule,
    QuizQuestion,
    QuizQuestionRevision,
)
from app.domain.community.src.rule.quiz import (
    QuizLibraryAccessMode,
    QuizRuleViolation,
    normalize_category_name,
    normalize_question_payload,
)
from app.port.exceptions import (
    BusinessException,
    ConflictException,
    ForbiddenException,
    NotFoundException,
    ValidationException,
)
from app.schemas.admin_quiz_contract import (
    AdminQuizBatchItemError,
    AdminQuizBatchRequest,
    AdminQuizBatchResponse,
    AdminQuizContentStatusUpdate,
    AdminQuizContentTreeResponse,
    AdminQuizKnowledgePointCreate,
    AdminQuizKnowledgePointResponse,
    AdminQuizKnowledgePointUpdate,
    AdminQuizLibraryAccessModeConvert,
    AdminQuizLibraryAccessModeConvertResponse,
    AdminQuizCourseBindingCreate,
    AdminQuizCourseOptionResponse,
    AdminQuizCourseBindingResponse,
    AdminQuizCourseBindingStatusUpdate,
    AdminQuizLibraryCreate,
    AdminQuizLibraryQuery,
    AdminQuizLibraryListItem,
    AdminQuizPracticeCounts,
    AdminQuizLibraryResponse,
    AdminQuizLibraryStatusUpdate,
    AdminQuizLibraryUpdate,
    AdminQuizMigrationIssueResponse,
    AdminQuizMigrationReportResponse,
    AdminQuizModuleCreate,
    AdminQuizModuleResponse,
    AdminQuizModuleUpdate,
    AdminQuizQuestionCreate,
    AdminQuizQuestionQuery,
    AdminQuizQuestionResponse,
    AdminQuizQuestionRevisionResponse,
    AdminQuizQuestionUpdate,
    AdminQuizVersionRequest,
)
from app.domain.certification.src.index import Course
from app.schemas.common import PaginatedData
from app.services.quiz_v2 import QuizV2Service
from app.services.course_entitlement import CourseEntitlementService
from app.utils.audit import sanitize_audit_value
from app.utils.excel import export_csv


_RESTORE_WINDOW = timedelta(days=30)
_ACCESS_MODE_TRANSITIONS = {
    QuizLibraryAccessMode.PENDING: {
        QuizLibraryAccessMode.PAID,
        QuizLibraryAccessMode.FREE,
        QuizLibraryAccessMode.COURSE_ENTITLEMENT,
        QuizLibraryAccessMode.ACTIVATION_CODE,
    },
    QuizLibraryAccessMode.FREE: {
        QuizLibraryAccessMode.PAID,
        QuizLibraryAccessMode.COURSE_ENTITLEMENT,
        QuizLibraryAccessMode.ACTIVATION_CODE,
    },
    QuizLibraryAccessMode.COURSE_ENTITLEMENT: {
        QuizLibraryAccessMode.PAID,
        QuizLibraryAccessMode.FREE,
        QuizLibraryAccessMode.ACTIVATION_CODE,
    },
    QuizLibraryAccessMode.PAID: {
        QuizLibraryAccessMode.FREE,
        QuizLibraryAccessMode.COURSE_ENTITLEMENT,
        QuizLibraryAccessMode.ACTIVATION_CODE,
    },
    QuizLibraryAccessMode.ACTIVATION_CODE: {
        QuizLibraryAccessMode.FREE,
        QuizLibraryAccessMode.COURSE_ENTITLEMENT,
        QuizLibraryAccessMode.PAID,
    },
}


class AdminQuizV2Service:
    _CONFLICT = "数据已被其他管理员修改，请刷新后重试"

    @staticmethod
    @asynccontextmanager
    async def _database(db=None):
        if db is not None:
            yield db
        else:
            async with get_db_ctx() as session:
                yield session

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _value(value: object) -> object:
        value = getattr(value, "value", value)
        if isinstance(value, datetime):
            return value.isoformat()
        return sanitize_audit_value(value)

    @classmethod
    def _audit(
        cls,
        db,
        *,
        admin_id: int,
        action: str,
        object_type: str,
        object_id: int | None,
        before: dict[str, object] | None = None,
        after: dict[str, object] | None = None,
        permission: str = "quiz_library_manage",
    ) -> None:
        changed_fields = None
        if before is not None and after is not None:
            changed_fields = {
                key: {
                    "before": cls._value(before.get(key)),
                    "after": cls._value(after.get(key)),
                }
                for key in after
                if before.get(key) != after.get(key)
            }
        request_id = request_id_var.get()
        db.add(
            QuizAdminAuditLog(
                actor_type="admin",
                admin_id=admin_id,
                permission=permission,
                request_id=None if request_id == "-" else request_id,
                ip_address=client_ip_var.get(),
                action=action,
                object_type=object_type,
                object_id=object_id,
                result="succeeded",
                changed_fields=changed_fields,
            )
        )

    @classmethod
    def _check_version(cls, entity, expected: int) -> None:
        if int(entity.lock_version) != expected:
            raise ConflictException(cls._CONFLICT)

    @staticmethod
    async def _locked(db, model, entity_id: int):
        return (
            await db.execute(
                select(model).where(model.id == entity_id).with_for_update()
            )
        ).scalar_one_or_none()

    @staticmethod
    def _library_fields(library: QuizLibrary) -> dict[str, object]:
        return {
            "name": library.name,
            "description": library.description,
            "cover_url": library.cover_url,
            "details": library.details,
            "access_mode": library.access_mode,
            "price_cents": library.price_cents,
            "vendor_tag": library.vendor_tag,
            "status": library.status,
            "v2_enabled": library.v2_enabled,
            "sort_order": library.sort_order,
        }

    @staticmethod
    def _module_fields(module: QuizModule) -> dict[str, object]:
        return {
            "name": module.name,
            "description": module.description,
            "status": module.status,
            "sort_order": module.sort_order,
        }

    @staticmethod
    def _point_fields(point: QuizKnowledgePoint) -> dict[str, object]:
        return {
            "module_id": point.module_id,
            "name": point.name,
            "description": point.description,
            "status": point.status,
            "sort_order": point.sort_order,
        }

    @staticmethod
    def _question_fields(question: QuizQuestion) -> dict[str, object]:
        return {
            "library_id": question.library_id,
            "knowledge_point_id": question.knowledge_point_id,
            "module_id": question.module_id,
            "status": question.status,
            "question_type": question.question_type,
            "question_text": question.question_text,
            "options": question.options,
            "option_image_urls": question.option_image_urls,
            "correct_answer": question.correct_answer,
            "explanation": question.explanation,
            "image_urls": question.image_urls,
            "score": question.score,
            "tags": list(question.tags or []),
            "current_revision_id": question.current_revision_id,
            "pending_revision_id": question.pending_revision_id,
            "deleted_at": question.deleted_at,
        }

    @staticmethod
    def _revision_response(
        revision: QuizQuestionRevision,
    ) -> AdminQuizQuestionRevisionResponse:
        response = AdminQuizQuestionRevisionResponse.model_validate(revision)
        response.image_urls = sign_quiz_media_urls(list(response.image_urls or []))
        response.option_image_urls = sign_quiz_media_map(response.option_image_urls)
        return response

    @classmethod
    async def _question_response(
        cls, db, question: QuizQuestion,
        revisions: dict[int, QuizQuestionRevision] | None = None,
    ) -> AdminQuizQuestionResponse:
        revision_ids = [
            revision_id
            for revision_id in (
                question.current_revision_id,
                question.pending_revision_id,
            )
            if revision_id is not None
        ]
        if revisions is None and revision_ids:
            revisions = {
                int(item.id): item
                for item in (
                    await db.execute(
                        select(QuizQuestionRevision).where(
                            QuizQuestionRevision.id.in_(revision_ids)
                        )
                    )
                ).scalars()
            }
        revisions = revisions or {}
        current = revisions.get(int(question.current_revision_id or 0))
        pending = revisions.get(int(question.pending_revision_id or 0))
        return AdminQuizQuestionResponse(
            id=int(question.id),
            import_default_ownership=bool(question.import_default_ownership),
            category_id=question.category_id,
            library_id=question.library_id,
            knowledge_point_id=question.knowledge_point_id,
            module_id=question.module_id,
            question_type=question.question_type,
            status=question.status,
            question_text=question.question_text,
            normalized_question_text=question.normalized_question_text,
            options=question.options,
            correct_answer=question.correct_answer,
            explanation=question.explanation,
            image_urls=sign_quiz_media_urls(list(question.image_urls or [])),
            option_image_urls=sign_quiz_media_map(dict(question.option_image_urls or {})),
            score=question.score,
            tags=list(question.tags or []),
            ever_published=bool(question.ever_published),
            published_at=question.published_at,
            disabled_at=question.disabled_at,
            deleted_at=question.deleted_at,
            restore_until=question.restore_until,
            current_revision_id=question.current_revision_id,
            current_revision_no=(int(current.revision_no) if current else None),
            pending_revision_id=question.pending_revision_id,
            pending_revision_no=(int(pending.revision_no) if pending else None),
            has_pending_revision=pending is not None,
            lock_version=int(question.lock_version),
            created_by=int(question.created_by),
            updated_by=int(question.updated_by),
            created_at=question.created_at,
            updated_at=question.updated_at,
        )

    @staticmethod
    async def _active_point(db, point_id: int) -> tuple[QuizLibrary, QuizModule, QuizKnowledgePoint]:
        row = (
            await db.execute(
                select(QuizLibrary, QuizModule, QuizKnowledgePoint)
                .join(QuizModule, QuizModule.library_id == QuizLibrary.id)
                .join(
                    QuizKnowledgePoint,
                    QuizKnowledgePoint.module_id == QuizModule.id,
                )
                .where(QuizKnowledgePoint.id == point_id)
                .with_for_update()
            )
        ).one_or_none()
        if row is None:
            raise NotFoundException("知识点")
        library, module, point = row
        ensure_library_in_scope(current_quiz_library_scope(), library)
        if library.status in {"archived", "deleted"}:
            raise BusinessException("已归档或删除题库不可写入题目")
        if module.status != "active" or point.status != "active":
            raise BusinessException("题目只能写入有效模块下的有效知识点")
        return library, module, point

    @staticmethod
    async def _ensure_library_scope(db, library_id: int | None) -> QuizLibrary | None:
        """按当前管理员范围校验题库可操作性；all 范围直接放行（保持既有查询量）。"""

        if current_quiz_library_scope() is QuizLibraryScope.ALL:
            return None
        library = await db.get(QuizLibrary, library_id) if library_id is not None else None
        if library is None:
            raise NotFoundException("题库")
        ensure_library_in_scope(current_quiz_library_scope(), library)
        return library

    @staticmethod
    async def _library_in_scope(db, library_id: int | None) -> bool:
        if current_quiz_library_scope() is QuizLibraryScope.ALL:
            return library_id is not None
        if library_id is None:
            return False
        library = await db.get(QuizLibrary, library_id)
        return library is not None and scope_allows(
            current_quiz_library_scope(), library.access_mode
        )

    @staticmethod
    async def _active_module(db, module_id: int) -> tuple[QuizLibrary, QuizModule]:
        """模块直挂题（quiz023）的位置校验：模块必须有效且属于可用题库。"""

        row = (
            await db.execute(
                select(QuizLibrary, QuizModule)
                .join(QuizLibrary, QuizModule.library_id == QuizLibrary.id)
                .where(QuizModule.id == module_id)
                .with_for_update()
            )
        ).one_or_none()
        if row is None:
            raise NotFoundException("模块")
        library, module = row
        ensure_library_in_scope(current_quiz_library_scope(), library)
        if library.status in {"archived", "deleted"}:
            raise BusinessException("已归档或删除题库不可写入题目")
        if module.status != "active":
            raise BusinessException("题目只能写入有效模块")
        return library, module

    @staticmethod
    def _normalize_question(
        *,
        question_type: object,
        question_text: object,
        options: object,
        correct_answer: object,
        explanation: object,
        image_urls: object,
        option_image_urls: object = None,
        require_publishable: bool,
        score: object = None,
        tags: object = None,
    ):
        try:
            return normalize_question_payload(
                question_type=question_type,
                question_text=question_text,
                options=options,
                correct_answer=correct_answer,
                explanation=explanation,
                image_urls=image_urls,
                option_image_urls=option_image_urls,
                require_publishable=require_publishable,
                score=score,
                tags=tags,
            )
        except QuizRuleViolation as exc:
            raise ValidationException(exc.message, [{"field": exc.field, "reason": exc.message}]) from exc

    @staticmethod
    async def _stem_taken(
        db,
        *,
        library_id: int,
        question_text_hash: str,
        exclude_id: int | None = None,
    ) -> bool:
        stmt = select(QuizQuestion.id).where(
            QuizQuestion.library_id == library_id,
            QuizQuestion.question_text_hash == question_text_hash,
            QuizQuestion.stem_reserved.is_(True),
        )
        if exclude_id is not None:
            stmt = stmt.where(QuizQuestion.id != exclude_id)
        return (await db.execute(stmt.limit(1))).scalar_one_or_none() is not None

    @staticmethod
    def _apply_content(question: QuizQuestion, normalized) -> None:
        question.question_type = normalized.question_type.value
        question.question_text = normalized.question_text
        question.normalized_question_text = normalized.normalized_question_text
        question.question_text_hash = normalized.question_text_hash
        question.options = normalized.options
        question.option_image_urls = normalized.option_image_urls
        question.correct_answer = normalized.correct_answer
        question.explanation = normalized.explanation
        question.image_urls = normalized.image_urls

    @staticmethod
    def _new_revision(
        question: QuizQuestion,
        normalized,
        *,
        revision_no: int,
        status: str,
        admin_id: int,
        published_at: datetime | None = None,
    ) -> QuizQuestionRevision:
        return QuizQuestionRevision(
            question_id=question.id,
            revision_no=revision_no,
            status=status,
            question_type=normalized.question_type.value,
            question_text=normalized.question_text,
            normalized_question_text=normalized.normalized_question_text,
            question_text_hash=normalized.question_text_hash,
            options=normalized.options,
            option_image_urls=normalized.option_image_urls,
            correct_answer=normalized.correct_answer,
            explanation=normalized.explanation,
            image_urls=normalized.image_urls,
            published_at=published_at,
            created_by=admin_id,
        )

    @staticmethod
    async def _library_counts(db, library_ids: list[int], *, count_questions: bool = True) -> dict[int, dict[str, int]]:
        counts = {
            library_id: {"issues": 0, "modules": 0, "points": 0, "questions": 0}
            for library_id in library_ids
        }
        if not library_ids:
            return counts
        queries = (
            (
                "issues",
                select(QuizMigrationIssue.library_id, func.count())
                .where(
                    QuizMigrationIssue.library_id.in_(library_ids),
                    QuizMigrationIssue.status == "open",
                )
                .group_by(QuizMigrationIssue.library_id),
            ),
            (
                "modules",
                select(QuizModule.library_id, func.count())
                .where(QuizModule.library_id.in_(library_ids), QuizModule.status != "deleted")
                .group_by(QuizModule.library_id),
            ),
            (
                "points",
                select(QuizKnowledgePoint.library_id, func.count())
                .where(
                    QuizKnowledgePoint.library_id.in_(library_ids),
                    QuizKnowledgePoint.status != "deleted",
                )
                .group_by(QuizKnowledgePoint.library_id),
            ),
            (
                "questions",
                select(QuizQuestion.library_id, func.count())
                .where(
                    QuizQuestion.library_id.in_(library_ids),
                    QuizQuestion.status != "deleted",
                )
                .group_by(QuizQuestion.library_id),
            ),
        )
        for field, stmt in queries:
            if field == "questions" and not count_questions:
                continue
            for library_id, count in (await db.execute(stmt)).all():
                counts[int(library_id)][field] = int(count)
        return counts

    @classmethod
    def _library_response(
        cls, library: QuizLibrary, counts: dict[str, int]
    ) -> AdminQuizLibraryResponse:
        return AdminQuizLibraryResponse(
            id=int(library.id),
            library_code=library.library_code,
            name=library.name,
            normalized_name=library.normalized_name,
            description=library.description,
            cover_url=library.cover_url,
            details=library.details,
            access_mode=library.access_mode,
            price_cents=int(library.price_cents or 0),
            vendor_tag=library.vendor_tag,
            system_kind=library.system_kind,
            migration_state=library.migration_state,
            status=library.status,
            v2_enabled=bool(library.v2_enabled),
            sort_order=int(library.sort_order),
            lock_version=int(library.lock_version),
            published_at=library.published_at,
            suspended_at=library.suspended_at,
            archived_at=library.archived_at,
            deleted_at=library.deleted_at,
            restore_until=library.restore_until,
            open_migration_issue_count=counts["issues"],
            module_count=counts["modules"],
            knowledge_point_count=counts["points"],
            question_count=counts["questions"],
            created_at=library.created_at,
            updated_at=library.updated_at,
        )

    async def list_libraries(
        self, query: AdminQuizLibraryQuery, *, include_practice_counts: bool = False
    ) -> list[AdminQuizLibraryListItem]:
        async with get_db_ctx() as db:
            stmt = select(QuizLibrary)
            if query.view == "working":
                stmt = stmt.where(QuizLibrary.status.in_(("draft", "published", "suspended")))
            elif query.view == "archived":
                stmt = stmt.where(QuizLibrary.status == "archived")
            elif query.view == "trash":
                stmt = stmt.where(QuizLibrary.status == "deleted")
            elif not query.include_deleted:
                stmt = stmt.where(QuizLibrary.status != "deleted")
            if query.status is not None:
                stmt = stmt.where(QuizLibrary.status == str(query.status))
            if query.access_mode is not None:
                stmt = stmt.where(QuizLibrary.access_mode == str(query.access_mode))
            scope_clause = library_scope_clause(current_quiz_library_scope(), QuizLibrary)
            if scope_clause is not None:
                stmt = stmt.where(scope_clause)
            if query.keyword:
                keyword = f"%{query.keyword.strip()}%"
                stmt = stmt.where(
                    or_(QuizLibrary.name.ilike(keyword), QuizLibrary.library_code.ilike(keyword))
                )
            libraries = list(
                (
                    await db.execute(
                        stmt.order_by(QuizLibrary.sort_order.asc(), QuizLibrary.id.asc())
                    )
                ).scalars()
            )
            ids = [int(item.id) for item in libraries]
            counts = await self._library_counts(db, ids, count_questions=not include_practice_counts)
            breakdown = await practice_count_breakdown(db, ids) if include_practice_counts else {}
            result = []
            for item in libraries:
                library_id = int(item.id)
                extra = {}
                if include_practice_counts:
                    practice_counts = breakdown[library_id]
                    counts[library_id]["questions"] = sum(practice_counts.values())
                    extra["practice_counts"] = AdminQuizPracticeCounts(**practice_counts)
                row = self._library_response(item, counts[library_id])
                result.append(AdminQuizLibraryListItem(**row.model_dump(), **extra))
            return result

    async def get_library(self, library_id: int) -> AdminQuizLibraryResponse:
        scope = current_quiz_library_scope()
        async with get_db_ctx() as db:
            library = await db.get(QuizLibrary, library_id)
            if library is None:
                raise NotFoundException("题库")
            ensure_library_in_scope(scope, library)
            counts = await self._library_counts(db, [library_id])
            return self._library_response(library, counts[library_id])

    async def create_library(
        self, data: AdminQuizLibraryCreate, *, admin_id: int
    ) -> AdminQuizLibraryResponse:
        name = normalize_category_name(data.name)
        if not scope_allows(current_quiz_library_scope(), str(data.access_mode)):
            raise ForbiddenException("当前管理员无权创建该类题库")
        library = QuizLibrary(
            name=name,
            normalized_name=name,
            description=data.description,
            cover_url=data.cover_url,
            details=data.details,
            access_mode=str(data.access_mode),
            price_cents=data.price_cents,
            vendor_tag=str(data.vendor_tag),
            system_kind="none",
            migration_state="ready",
            status="draft",
            v2_enabled=False,
            name_reserved=True,
            sort_order=data.sort_order,
            lock_version=1,
            created_by=admin_id,
            updated_by=admin_id,
        )
        self._validate_library_price(library)
        async with get_db_ctx() as db:
            db.add(library)
            try:
                await db.flush()
                self._audit(
                    db,
                    admin_id=admin_id,
                    action="library.create",
                    object_type="library",
                    object_id=int(library.id),
                    before={},
                    after=self._library_fields(library),
                )
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise ValidationException("题库名称已存在") from exc
            await db.refresh(library)
            return self._library_response(
                library,
                {"issues": 0, "modules": 0, "points": 0, "questions": 0},
            )

    async def update_library(
        self,
        library_id: int,
        data: AdminQuizLibraryUpdate,
        *,
        admin_id: int,
        _db=None,
    ) -> AdminQuizLibraryResponse:
        async with self._database(_db) as db:
            library = await self._locked(db, QuizLibrary, library_id)
            if library is None:
                raise NotFoundException("题库")
            scope = current_quiz_library_scope()
            ensure_library_in_scope(scope, library)
            self._check_version(library, data.lock_version)
            if library.status in {"archived", "deleted"}:
                raise BusinessException("已归档或删除题库不可编辑")
            before = self._library_fields(library)
            fields = data.model_fields_set - {"lock_version"}
            for field in ("description", "cover_url", "details", "sort_order", "price_cents"):
                if field in fields:
                    setattr(library, field, getattr(data, field))
            if "name" in fields and data.name is not None:
                library.name = normalize_category_name(data.name)
                library.normalized_name = library.name
            if "access_mode" in fields and data.access_mode is not None:
                if not scope_allows(scope, str(data.access_mode)):
                    raise ForbiddenException("无权把题库改为该访问模式")
                library.access_mode = str(data.access_mode)
            if "vendor_tag" in fields and data.vendor_tag is not None:
                library.vendor_tag = str(data.vendor_tag)
            if "v2_enabled" in fields and data.v2_enabled is not None:
                library.v2_enabled = data.v2_enabled
            if {"access_mode", "price_cents"} & fields:
                self._validate_library_price(library)
            if library.v2_enabled and ({"access_mode", "v2_enabled"} & fields):
                await self._validate_enabled_library_access(db, library)
            access_changed = (
                before["access_mode"] != library.access_mode
                or before["v2_enabled"] != library.v2_enabled
            )
            if access_changed:
                await self._sync_library_sessions(db, library_id)
            library.updated_by = admin_id
            library.lock_version += 1
            self._audit(
                db,
                admin_id=admin_id,
                action="library.update",
                object_type="library",
                object_id=library_id,
                before=before,
                after=self._library_fields(library),
                permission="quiz_library_manage",
            )
            try:
                if _db is None:
                    await db.commit()
                else:
                    await db.flush()
            except IntegrityError as exc:
                await db.rollback()
                raise ValidationException("题库名称已存在") from exc
            await db.refresh(library)
            counts = await self._library_counts(db, [library_id])
            return self._library_response(library, counts[library_id])

    async def convert_library_access_mode(
        self,
        library_id: int,
        data: AdminQuizLibraryAccessModeConvert,
        *,
        admin_id: int,
    ) -> AdminQuizLibraryAccessModeConvertResponse:
        async with get_db_ctx() as db:
            library = await self._locked(db, QuizLibrary, library_id)
            if library is None:
                raise NotFoundException("题库")
            self._check_version(library, data.lock_version)
            if library.status in {"archived", "deleted"}:
                raise BusinessException("已归档或删除题库不可转换访问模式")

            current_mode = QuizLibraryAccessMode(library.access_mode)
            target_mode = QuizLibraryAccessMode(data.target_mode)
            if target_mode not in _ACCESS_MODE_TRANSITIONS[current_mode]:
                raise ValidationException("当前访问模式不能转换为目标访问模式")

            before = self._library_fields(library)
            library.access_mode = str(target_mode)
            if data.price_cents is not None:
                library.price_cents = data.price_cents
            self._validate_library_price(library)
            if library.v2_enabled:
                await self._validate_enabled_library_access(db, library)
            sessions_affected = await self._sync_library_sessions(db, library_id)
            library.updated_by = admin_id
            library.lock_version += 1
            self._audit(
                db,
                admin_id=admin_id,
                action="library.convert_access_mode",
                object_type="library",
                object_id=library_id,
                before=before,
                after=self._library_fields(library),
                permission="quiz_library_manage",
            )
            await db.commit()
            await db.refresh(library)
            counts = await self._library_counts(db, [library_id])
            return AdminQuizLibraryAccessModeConvertResponse(
                library=self._library_response(library, counts[library_id]),
                sessions_affected=sessions_affected,
            )

    @staticmethod
    def _validate_library_price(library: QuizLibrary) -> None:
        if library.access_mode == "paid" and (library.price_cents or 0) <= 0:
            raise ValidationException("付费题库必须设置大于0的价格（分）；实际兑换积分在积分商城配置")

    async def _validate_enabled_library_access(self, db, library: QuizLibrary) -> None:
        if library.status != "published":
            raise BusinessException("只有已发布题库可以启用 V2 用户入口")
        blockers = await self._publication_blockers(db, library)
        if blockers:
            raise BusinessException("；".join(blockers))
        if library.access_mode == "course_entitlement":
            active_binding_count = int(
                (
                    await db.execute(
                        select(func.count()).where(
                            QuizCourseLibraryBinding.library_id == library.id,
                            QuizCourseLibraryBinding.status == "active",
                        )
                    )
                ).scalar()
                or 0
            )
            if active_binding_count == 0:
                raise BusinessException("课程权益题库至少需要一个有效课程绑定；请先关闭用户入口，切换模式并绑定课程后再重新开启")

    async def _sync_library_sessions(self, db, library_id: int) -> int:
        return await QuizV2Service.sync_sessions_for_library(
            db, library_id, now=self._now()
        )

    async def _publication_blockers(self, db, library: QuizLibrary) -> list[str]:
        blockers: list[str] = []
        # Relaxed per 2026-10-27 product decision: cover and description are
        # optional — the miniprogram renders a placeholder for empty covers
        # and the public catalog coerces both fields to "".
        if library.access_mode == "access_mode_pending":
            blockers.append("访问模式未确认")
        open_issues = int(
            (
                await db.execute(
                    select(func.count()).where(
                        QuizMigrationIssue.library_id == library.id,
                        QuizMigrationIssue.status == "open",
                        QuizMigrationIssue.severity == "blocking",
                    )
                )
            ).scalar()
            or 0
        )
        if open_issues:
            blockers.append(f"仍有 {open_issues} 个迁移阻断项")
        system_questions = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(QuizQuestion)
                    .join(QuizModule, QuizModule.id == QuizQuestion.module_id)
                    .outerjoin(
                        QuizKnowledgePoint,
                        QuizKnowledgePoint.id == QuizQuestion.knowledge_point_id,
                    )
                    .where(
                        QuizQuestion.library_id == library.id,
                        QuizQuestion.status != "deleted",
                        or_(
                            QuizModule.system_kind != "none",
                            QuizKnowledgePoint.system_kind != "none",
                        ),
                    )
                )
            ).scalar()
            or 0
        )
        if system_questions:
            blockers.append(f"仍有 {system_questions} 道待整理题目")
        published_count = await db.scalar(
            practice_pool(select(func.count())).where(QuizQuestion.library_id == library.id)
        )
        if published_count == 0:
            blockers.append("没有有效的模块、知识点和已发布题目路径；请先创建或启用模块、知识点，并发布至少一道题目的修订，再发布题库")
        return blockers

    @classmethod
    async def _reconcile_library_migration_issues(
        cls,
        db,
        library: QuizLibrary,
        *,
        now: datetime,
    ) -> dict[str, int]:
        """Re-evaluate migration issues against the current V2 ownership tree.

        Migration issues describe work to be performed, not permanent facts.
        A structural issue is resolved after its question has been moved out of
        system holding nodes (or deleted). Duplicate-stem issues additionally
        require the question to reclaim the library-wide stem reservation.
        Resolved issues can reopen if a deleted legacy question is restored
        into an unresolved system location.
        """

        issues = list(
            (
                await db.execute(
                    select(QuizMigrationIssue)
                    .where(QuizMigrationIssue.library_id == library.id)
                    .order_by(QuizMigrationIssue.id.asc())
                    .with_for_update()
                )
            ).scalars()
        )
        question_ids = {
            int(issue.legacy_id)
            for issue in issues
            if issue.legacy_object_type == "question"
        }
        category_ids = {
            int(issue.legacy_id)
            for issue in issues
            if issue.legacy_object_type == "category"
        }
        question_predicates = []
        if question_ids:
            question_predicates.append(QuizQuestion.id.in_(question_ids))
        if category_ids:
            question_predicates.append(QuizQuestion.category_id.in_(category_ids))
        questions = (
            list(
                (
                    await db.execute(
                        select(QuizQuestion).where(or_(*question_predicates))
                    )
                ).scalars()
            )
            if question_predicates
            else []
        )
        questions_by_id = {int(item.id): item for item in questions}
        point_ids = {
            int(item.knowledge_point_id)
            for item in questions
            if item.knowledge_point_id is not None
        }
        points = (
            {
                int(item.id): item
                for item in (
                    await db.execute(
                        select(QuizKnowledgePoint).where(
                            QuizKnowledgePoint.id.in_(point_ids)
                        )
                    )
                ).scalars()
            }
            if point_ids
            else {}
        )
        # quiz023：直挂题的模块位置直接取 question.module_id。
        module_ids = {int(item.module_id) for item in points.values()} | {
            int(item.module_id)
            for item in questions
            if item.module_id is not None
        }
        modules = (
            {
                int(item.id): item
                for item in (
                    await db.execute(
                        select(QuizModule).where(QuizModule.id.in_(module_ids))
                    )
                ).scalars()
            }
            if module_ids
            else {}
        )

        def has_normal_location(question: QuizQuestion) -> bool:
            if question.status == "deleted" or int(question.library_id or 0) != int(library.id):
                return True
            module = modules.get(int(question.module_id or 0))
            if (
                module is None
                or module.status == "deleted"
                or module.system_kind != "none"
                or int(module.library_id) != int(library.id)
            ):
                return False
            if question.knowledge_point_id is None:
                return True
            point = points.get(int(question.knowledge_point_id))
            return bool(
                point is not None
                and int(point.library_id) == int(library.id)
                and point.status != "deleted"
                and point.system_kind == "none"
            )

        resolved_count = 0
        reopened_count = 0
        structural_codes = {
            "question_attached_to_library",
            "question_attached_to_module",
            "invalid_legacy_hierarchy",
        }
        for issue in issues:
            resolved = False
            if issue.legacy_object_type == "question":
                question = questions_by_id.get(int(issue.legacy_id))
                if (
                    question is None
                    or question.status == "deleted"
                    or int(question.library_id or 0) != int(library.id)
                ):
                    resolved = True
                elif issue.issue_code == "duplicate_question_stem_in_library":
                    resolved = bool(question.stem_reserved)
                elif issue.issue_code in structural_codes:
                    resolved = has_normal_location(question)
            elif (
                issue.legacy_object_type == "category"
                and issue.issue_code == "invalid_legacy_hierarchy"
            ):
                affected = [
                    question
                    for question in questions
                    if question.category_id == issue.legacy_id
                    and int(question.library_id or 0) == int(library.id)
                ]
                resolved = all(has_normal_location(question) for question in affected)

            desired_status = "resolved" if resolved else "open"
            if issue.status == desired_status:
                continue
            if resolved:
                resolved_count += 1
                issue.resolved_at = now
            else:
                reopened_count += 1
                issue.resolved_at = None
            issue.status = desired_status

        await db.flush()
        open_count = sum(1 for issue in issues if issue.status == "open")
        open_blocking_count = sum(
            1
            for issue in issues
            if issue.status == "open" and issue.severity == "blocking"
        )
        system_question_count = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(QuizQuestion)
                    .join(QuizModule, QuizModule.id == QuizQuestion.module_id)
                    .outerjoin(
                        QuizKnowledgePoint,
                        QuizKnowledgePoint.id == QuizQuestion.knowledge_point_id,
                    )
                    .where(
                        QuizQuestion.library_id == library.id,
                        QuizQuestion.status != "deleted",
                        or_(
                            QuizModule.system_kind != "none",
                            QuizKnowledgePoint.system_kind != "none",
                        ),
                    )
                )
            ).scalar()
            or 0
        )
        library.migration_state = (
            "ready"
            if open_blocking_count == 0 and system_question_count == 0
            else "needs_organization"
        )
        return {
            "resolved": resolved_count,
            "reopened": reopened_count,
            "open": open_count,
            "open_blocking": open_blocking_count,
            "system_questions": system_question_count,
        }

    @classmethod
    async def _ensure_published_library_remains_usable(
        cls,
        db,
        library_id: int,
        *,
        excluded_question_ids: set[int] | None = None,
        excluded_module_ids: set[int] | None = None,
        excluded_point_ids: set[int] | None = None,
    ) -> None:
        """Serialize destructive content transitions and protect the live pool.

        A published library must always retain at least one effective
        ``module -> knowledge point -> published question`` path.  Locking the
        library row makes concurrent disables observe one another instead of
        both accepting the same last remaining path.
        """

        library = (
            await db.execute(
                select(QuizLibrary)
                .where(QuizLibrary.id == library_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if library is None:
            raise NotFoundException("题库")
        if library.status != "published":
            return

        stmt = practice_pool(select(func.count())).where(QuizQuestion.library_id == library_id)
        if excluded_question_ids:
            stmt = stmt.where(QuizQuestion.id.not_in(excluded_question_ids))
        if excluded_module_ids:
            stmt = stmt.where(QuizModule.id.not_in(excluded_module_ids))
        if excluded_point_ids:
            stmt = stmt.where(QuizKnowledgePoint.id.not_in(excluded_point_ids))
        remaining = int((await db.execute(stmt)).scalar() or 0)
        if remaining == 0:
            raise BusinessException(
                "已发布题库必须保留至少一条有效的模块、知识点和已发布题目路径；"
                "如需紧急清空，请先停用题库"
            )

    async def transition_library(
        self,
        library_id: int,
        data: AdminQuizLibraryStatusUpdate,
        *,
        admin_id: int,
        _db=None,
    ) -> AdminQuizLibraryResponse:
        async with self._database(_db) as db:
            library = await self._locked(db, QuizLibrary, library_id)
            if library is None:
                raise NotFoundException("题库")
            ensure_library_in_scope(current_quiz_library_scope(), library)
            self._check_version(library, data.lock_version)
            now = self._now()
            before = self._library_fields(library)
            action = data.action
            if action == "publish":
                if library.status != "draft":
                    raise BusinessException("仅草稿题库可以发布")
                await self._reconcile_library_migration_issues(
                    db, library, now=now
                )
                blockers = await self._publication_blockers(db, library)
                if blockers:
                    raise BusinessException("；".join(blockers))
                library.status = "published"
                library.published_at = now
                library.migration_state = "ready"
            elif action == "reconcile_migration":
                if library.status != "draft":
                    raise BusinessException("只有草稿题库可以重新检查迁移问题")
                await self._reconcile_library_migration_issues(
                    db, library, now=now
                )
            elif action == "suspend":
                if library.status != "published":
                    raise BusinessException("仅已发布题库可以停用")
                library.status = "suspended"
                library.suspended_at = now
                library.v2_enabled = False
            elif action == "restore":
                if library.status != "suspended":
                    raise BusinessException("仅已停用题库可以恢复")
                blockers = await self._publication_blockers(db, library)
                if blockers:
                    raise BusinessException("；".join(blockers))
                library.status = "published"
                library.suspended_at = None
            elif action == "archive":
                if library.status not in {"published", "suspended"}:
                    raise BusinessException("仅已发布或停用题库可以归档")
                active_questions = int(
                    (
                        await db.execute(
                            select(func.count()).where(
                                QuizQuestion.library_id == library_id,
                                QuizQuestion.status == "published",
                            )
                        )
                    ).scalar()
                    or 0
                )
                if active_questions:
                    raise BusinessException("归档前必须停用全部已发布题目")
                library.status = "archived"
                library.archived_at = now
                library.v2_enabled = False
            elif action == "delete":
                if library.status not in {"draft", "archived"}:
                    raise BusinessException("只有未发布或已归档题库可以删除")
                library.status = "deleted"
                library.deleted_at = now
                library.restore_until = now + _RESTORE_WINDOW
                library.v2_enabled = False
            elif action == "undo_delete":
                if library.status != "deleted":
                    raise BusinessException("只有已删除题库可以撤销删除")
                if library.restore_until is None or library.restore_until <= now:
                    raise BusinessException("删除已超过 30 天，无法撤销")
                # archived_at 在归档与撤销删除全程不清除：NULL 即删自草稿，
                # 恢复回草稿；非空即删自已归档，恢复回归档。
                library.status = (
                    "draft" if library.archived_at is None else "archived"
                )
                library.deleted_at = None
                library.restore_until = None
                library.v2_enabled = False
            else:  # protected by Pydantic, retained for direct callers
                raise BusinessException("不支持的题库状态操作")
            if action in {"suspend", "restore", "archive", "delete"}:
                await QuizV2Service.sync_sessions_for_library(
                    db, library_id, now=now
                )
            library.updated_by = admin_id
            library.lock_version += 1
            self._audit(
                db,
                admin_id=admin_id,
                action=f"library.{action}",
                object_type="library",
                object_id=library_id,
                before=before,
                after=self._library_fields(library),
            )
            if _db is None:
                await db.commit()
            else:
                await db.flush()
            await db.refresh(library)
            counts = await self._library_counts(db, [library_id])
            return self._library_response(library, counts[library_id])

    async def list_course_options(
        self,
        *,
        keyword: str | None = None,
        limit: int = 100,
    ) -> list[AdminQuizCourseOptionResponse]:
        """Return only fields needed by the quiz course-binding selector.

        Quiz administrators intentionally cannot call the general course
        management API.  Keeping this projection under ``/admin/quiz`` lets
        them complete course binding without granting ``course:list`` or
        exposing course-management fields.
        """

        async with get_db_ctx() as db:
            query = select(Course.id, Course.title, Course.status).where(
                Course.status == "published"
            )
            if keyword and keyword.strip():
                query = query.where(Course.title.ilike(f"%{keyword.strip()}%"))
            rows = (
                await db.execute(
                    query.order_by(Course.title.asc(), Course.id.asc()).limit(limit)
                )
            ).all()
            return [
                AdminQuizCourseOptionResponse(
                    id=row.id, title=row.title, status=row.status
                )
                for row in rows
            ]

    async def list_course_bindings(
        self, library_id: int
    ) -> list[AdminQuizCourseBindingResponse]:
        async with get_db_ctx() as db:
            library = await db.get(QuizLibrary, library_id)
            if library is None:
                raise NotFoundException("题库")
            ensure_library_in_scope(current_quiz_library_scope(), library)
            bindings = list(
                (
                    await db.execute(
                        select(QuizCourseLibraryBinding)
                        .where(QuizCourseLibraryBinding.library_id == library_id)
                        .order_by(QuizCourseLibraryBinding.id.asc())
                    )
                ).scalars()
            )
            return [
                AdminQuizCourseBindingResponse.model_validate(item)
                for item in bindings
            ]

    async def create_course_binding(
        self,
        library_id: int,
        data: AdminQuizCourseBindingCreate,
        *,
        admin_id: int,
    ) -> AdminQuizCourseBindingResponse:
        async with get_db_ctx() as db:
            await self._ensure_library_scope(db, library_id)
        job = await CourseEntitlementService.create_binding(
            data.course_id, library_id, admin_id=admin_id
        )
        async with get_db_ctx() as db:
            binding = await db.get(QuizCourseLibraryBinding, job.binding_id)
            if binding is None:
                raise NotFoundException("课程题库绑定")
            await db.refresh(binding)
            return AdminQuizCourseBindingResponse.model_validate(binding)

    async def set_course_binding_status(
        self,
        binding_id: int,
        data: AdminQuizCourseBindingStatusUpdate,
        *,
        admin_id: int,
    ) -> AdminQuizCourseBindingResponse:
        async with get_db_ctx() as db:
            existing = await db.get(QuizCourseLibraryBinding, binding_id)
            if existing is None:
                raise NotFoundException("课程题库绑定")
            await self._ensure_library_scope(db, existing.library_id)
        await CourseEntitlementService.set_binding_status(
            binding_id,
            str(data.status),
            admin_id=admin_id,
            expected_lock_version=data.lock_version,
        )
        async with get_db_ctx() as db:
            binding = await db.get(QuizCourseLibraryBinding, binding_id)
            if binding is None:
                raise NotFoundException("课程题库绑定")
            await db.refresh(binding)
            return AdminQuizCourseBindingResponse.model_validate(binding)

    @staticmethod
    def _point_response(
        point: QuizKnowledgePoint, question_count: int = 0
    ) -> AdminQuizKnowledgePointResponse:
        return AdminQuizKnowledgePointResponse(
            id=int(point.id),
            library_id=int(point.library_id),
            module_id=int(point.module_id),
            name=point.name,
            normalized_name=point.normalized_name,
            description=point.description,
            status=point.status,
            system_kind=point.system_kind,
            is_import_default=bool(point.is_import_default),
            sort_order=int(point.sort_order),
            lock_version=int(point.lock_version),
            question_count=question_count,
            disabled_at=point.disabled_at,
            deleted_at=point.deleted_at,
            restore_until=point.restore_until,
            created_at=point.created_at,
            updated_at=point.updated_at,
        )

    @classmethod
    def _module_response(
        cls,
        module: QuizModule,
        points: list[QuizKnowledgePoint],
        question_counts: dict[int, int],
        direct_question_counts: dict[int, int] | None = None,
    ) -> AdminQuizModuleResponse:
        point_responses = [
            cls._point_response(point, question_counts.get(int(point.id), 0))
            for point in points
        ]
        direct_count = (
            (direct_question_counts or {}).get(int(module.id), 0)
        )
        return AdminQuizModuleResponse(
            id=int(module.id),
            library_id=int(module.library_id),
            name=module.name,
            normalized_name=module.normalized_name,
            description=module.description,
            status=module.status,
            system_kind=module.system_kind,
            is_import_default=bool(module.is_import_default),
            sort_order=int(module.sort_order),
            lock_version=int(module.lock_version),
            # 模块总题量含直挂题（quiz023）。
            question_count=sum(item.question_count for item in point_responses)
            + direct_count,
            direct_question_count=direct_count,
            knowledge_points=point_responses,
            disabled_at=module.disabled_at,
            deleted_at=module.deleted_at,
            restore_until=module.restore_until,
            created_at=module.created_at,
            updated_at=module.updated_at,
        )

    async def get_content_tree(self, library_id: int) -> AdminQuizContentTreeResponse:
        scope = current_quiz_library_scope()
        async with get_db_ctx() as db:
            library = await db.get(QuizLibrary, library_id)
            if library is None:
                raise NotFoundException("题库")
            ensure_library_in_scope(scope, library)
            modules = list(
                (
                    await db.execute(
                        select(QuizModule)
                        .where(QuizModule.library_id == library_id)
                        .order_by(QuizModule.sort_order.asc(), QuizModule.id.asc())
                    )
                ).scalars()
            )
            points = list(
                (
                    await db.execute(
                        select(QuizKnowledgePoint)
                        .where(
                            QuizKnowledgePoint.library_id == library_id,
                        )
                        .order_by(
                            QuizKnowledgePoint.module_id.asc(),
                            QuizKnowledgePoint.sort_order.asc(),
                            QuizKnowledgePoint.id.asc(),
                        )
                    )
                ).scalars()
            )
            question_counts = {
                int(point_id): int(count)
                for point_id, count in (
                    await db.execute(
                        select(QuizQuestion.knowledge_point_id, func.count())
                        .where(
                            QuizQuestion.library_id == library_id,
                            QuizQuestion.knowledge_point_id.is_not(None),
                            QuizQuestion.status != "deleted",
                        )
                        .group_by(QuizQuestion.knowledge_point_id)
                    )
                ).all()
            }
            # 直挂模块的题目（无知识点）单独计数，供树展示与模块题量。
            direct_question_counts = {
                int(module_id): int(count)
                for module_id, count in (
                    await db.execute(
                        select(QuizQuestion.module_id, func.count())
                        .where(
                            QuizQuestion.library_id == library_id,
                            QuizQuestion.module_id.is_not(None),
                            QuizQuestion.knowledge_point_id.is_(None),
                            QuizQuestion.status != "deleted",
                        )
                        .group_by(QuizQuestion.module_id)
                    )
                ).all()
            }
            by_module: dict[int, list[QuizKnowledgePoint]] = {}
            for point in points:
                by_module.setdefault(int(point.module_id), []).append(point)
            return AdminQuizContentTreeResponse(
                library_id=library_id,
                modules=[
                    self._module_response(
                        module,
                        by_module.get(int(module.id), []),
                        question_counts,
                        direct_question_counts,
                    )
                    for module in modules
                ],
            )

    async def create_module(
        self, data: AdminQuizModuleCreate, *, admin_id: int
    ) -> AdminQuizModuleResponse:
        name = normalize_category_name(data.name)
        async with get_db_ctx() as db:
            library = await self._locked(db, QuizLibrary, data.library_id)
            if library is None:
                raise NotFoundException("题库")
            ensure_library_in_scope(current_quiz_library_scope(), library)
            if library.status in {"archived", "deleted"}:
                raise BusinessException("已归档或删除题库不可新增模块")
            module = QuizModule(
                library_id=data.library_id,
                name=name,
                normalized_name=name,
                description=data.description,
                status="active",
                system_kind="none",
                name_reserved=True,
                sort_order=data.sort_order,
                lock_version=1,
                created_by=admin_id,
                updated_by=admin_id,
            )
            db.add(module)
            try:
                await db.flush()
                self._audit(
                    db,
                    admin_id=admin_id,
                    action="module.create",
                    object_type="module",
                    object_id=int(module.id),
                    before={},
                    after=self._module_fields(module),
                    permission="quiz_content_edit",
                )
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise ValidationException("同一题库内模块名称不能重复") from exc
            await db.refresh(module)
            return self._module_response(module, [], {})

    async def update_module(
        self, module_id: int, data: AdminQuizModuleUpdate, *, admin_id: int
    ) -> AdminQuizModuleResponse:
        async with get_db_ctx() as db:
            module = await self._locked(db, QuizModule, module_id)
            if module is None:
                raise NotFoundException("模块")
            await self._ensure_library_scope(db, module.library_id)
            self._check_version(module, data.lock_version)
            # quiz023：默认/迁移模块（system_kind 非 none）允许改名，删除闸门不变。
            if module.status == "deleted":
                raise BusinessException("已删除模块不可编辑")
            before = self._module_fields(module)
            fields = data.model_fields_set - {"lock_version"}
            if "name" in fields and data.name is not None:
                module.name = normalize_category_name(data.name)
                module.normalized_name = module.name
            for field in ("description", "sort_order"):
                if field in fields:
                    setattr(module, field, getattr(data, field))
            module.updated_by = admin_id
            module.lock_version += 1
            self._audit(
                db,
                admin_id=admin_id,
                action="module.update",
                object_type="module",
                object_id=module_id,
                before=before,
                after=self._module_fields(module),
                permission="quiz_content_edit",
            )
            try:
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise ValidationException("同一题库内模块名称不能重复") from exc
            await db.refresh(module)
            return self._module_response(module, [], {})

    async def set_module_status(
        self, module_id: int, data: AdminQuizContentStatusUpdate, *, admin_id: int
    ) -> AdminQuizModuleResponse:
        async with get_db_ctx() as db:
            module = await self._locked(db, QuizModule, module_id)
            if module is None:
                raise NotFoundException("模块")
            await self._ensure_library_scope(db, module.library_id)
            self._check_version(module, data.lock_version)
            # quiz023：默认/迁移模块允许停用/启用，删除闸门不变。
            if module.status == "deleted":
                raise BusinessException("已删除模块不可变更状态")
            target = str(data.status)
            if module.status == target:
                raise BusinessException("模块已经是目标状态")
            if target == "disabled":
                await self._ensure_published_library_remains_usable(
                    db,
                    int(module.library_id),
                    excluded_module_ids={module_id},
                )
            before = self._module_fields(module)
            module.status = target
            module.disabled_at = self._now() if target == "disabled" else None
            module.updated_by = admin_id
            module.lock_version += 1
            self._audit(
                db,
                admin_id=admin_id,
                action=f"module.{target}",
                object_type="module",
                object_id=module_id,
                before=before,
                after=self._module_fields(module),
                permission="quiz_content_edit",
            )
            await db.commit()
            await db.refresh(module)
            return self._module_response(module, [], {})

    async def delete_module(
        self, module_id: int, data: AdminQuizVersionRequest, *, admin_id: int
    ) -> None:
        async with get_db_ctx() as db:
            module = await self._locked(db, QuizModule, module_id)
            if module is None:
                raise NotFoundException("模块")
            await self._ensure_library_scope(db, module.library_id)
            self._check_version(module, data.lock_version)
            if module.system_kind != "none":
                raise BusinessException("系统待整理模块需先清空，由迁移清理流程移除")
            if module.status != "disabled":
                raise BusinessException("只有已停用模块可以删除")
            point_count = int(
                (
                    await db.execute(
                        select(func.count()).where(
                            QuizKnowledgePoint.module_id == module_id,
                            QuizKnowledgePoint.status != "deleted",
                        )
                    )
                ).scalar()
                or 0
            )
            if point_count:
                raise BusinessException(f"模块仍有 {point_count} 个知识点，请先逐项删除")
            question_count = int(
                (
                    await db.execute(
                        select(func.count()).where(
                            QuizQuestion.module_id == module_id,
                            QuizQuestion.status != "deleted",
                        )
                    )
                ).scalar()
                or 0
            )
            if question_count:
                raise BusinessException(
                    f"模块仍有 {question_count} 道题目，请先移走或清空题目后再删除"
                )
            before = self._module_fields(module)
            now = self._now()
            module.status = "deleted"
            module.deleted_at = now
            module.restore_until = now + _RESTORE_WINDOW
            module.updated_by = admin_id
            module.lock_version += 1
            self._audit(
                db,
                admin_id=admin_id,
                action="module.delete",
                object_type="module",
                object_id=module_id,
                before=before,
                after=self._module_fields(module),
                permission="quiz_content_edit",
            )
            await db.commit()

    async def undo_delete_module(
        self, module_id: int, data: AdminQuizVersionRequest, *, admin_id: int
    ) -> AdminQuizModuleResponse:
        async with get_db_ctx() as db:
            module = await self._locked(db, QuizModule, module_id)
            if module is None:
                raise NotFoundException("模块")
            await self._ensure_library_scope(db, module.library_id)
            self._check_version(module, data.lock_version)
            now = self._now()
            if module.status != "deleted":
                raise BusinessException("只有已删除模块可以撤销删除")
            if module.restore_until is None or module.restore_until <= now:
                raise BusinessException("删除已超过 30 天，无法撤销")
            before = self._module_fields(module)
            module.status = "disabled"
            module.deleted_at = None
            module.restore_until = None
            module.updated_by = admin_id
            module.lock_version += 1
            self._audit(
                db,
                admin_id=admin_id,
                action="module.undo_delete",
                object_type="module",
                object_id=module_id,
                before=before,
                after=self._module_fields(module),
                permission="quiz_content_edit",
            )
            await db.commit()
            await db.refresh(module)
            return self._module_response(module, [], {})

    async def create_knowledge_point(
        self, data: AdminQuizKnowledgePointCreate, *, admin_id: int
    ) -> AdminQuizKnowledgePointResponse:
        name = normalize_category_name(data.name)
        async with get_db_ctx() as db:
            module = await self._locked(db, QuizModule, data.module_id)
            if module is None:
                raise NotFoundException("模块")
            ensure_library_in_scope(
                current_quiz_library_scope(),
                await self._locked(db, QuizLibrary, module.library_id),
            )
            if module.status != "active" or module.system_kind != "none":
                raise BusinessException("目标模块不可用")
            point = QuizKnowledgePoint(
                library_id=module.library_id,
                module_id=module.id,
                name=name,
                normalized_name=name,
                description=data.description,
                status="active",
                system_kind="none",
                name_reserved=True,
                sort_order=data.sort_order,
                lock_version=1,
                created_by=admin_id,
                updated_by=admin_id,
            )
            db.add(point)
            try:
                await db.flush()
                self._audit(
                    db,
                    admin_id=admin_id,
                    action="knowledge_point.create",
                    object_type="knowledge_point",
                    object_id=int(point.id),
                    before={},
                    after=self._point_fields(point),
                    permission="quiz_content_edit",
                )
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise ValidationException("同一模块内知识点名称不能重复") from exc
            await db.refresh(point)
            return self._point_response(point)

    async def update_knowledge_point(
        self,
        point_id: int,
        data: AdminQuizKnowledgePointUpdate,
        *,
        admin_id: int,
    ) -> AdminQuizKnowledgePointResponse:
        async with get_db_ctx() as db:
            point = await self._locked(db, QuizKnowledgePoint, point_id)
            if point is None:
                raise NotFoundException("知识点")
            await self._ensure_library_scope(db, point.library_id)
            self._check_version(point, data.lock_version)
            # quiz023：默认/未分类知识点（system_kind 非 none）允许改名，删除闸门见 delete。
            if point.status == "deleted":
                raise BusinessException("已删除知识点不可编辑")
            before = self._point_fields(point)
            fields = data.model_fields_set - {"lock_version"}
            if "module_id" in fields and data.module_id is not None:
                target = await self._locked(db, QuizModule, data.module_id)
                if target is None:
                    raise NotFoundException("目标模块")
                if (
                    target.library_id != point.library_id
                    or target.status != "active"
                    or target.system_kind != "none"
                ):
                    raise BusinessException("知识点只能移动到同一题库的启用模块")
                point.module_id = target.id
            if "name" in fields and data.name is not None:
                point.name = normalize_category_name(data.name)
                point.normalized_name = point.name
            for field in ("description", "sort_order"):
                if field in fields:
                    setattr(point, field, getattr(data, field))
            point.updated_by = admin_id
            point.lock_version += 1
            self._audit(
                db,
                admin_id=admin_id,
                action="knowledge_point.update",
                object_type="knowledge_point",
                object_id=point_id,
                before=before,
                after=self._point_fields(point),
                permission="quiz_content_edit",
            )
            try:
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise ValidationException("目标模块内知识点名称不能重复") from exc
            await db.refresh(point)
            question_count = int(
                (
                    await db.execute(
                        select(func.count()).where(
                            QuizQuestion.knowledge_point_id == point_id,
                            QuizQuestion.status != "deleted",
                        )
                    )
                ).scalar()
                or 0
            )
            return self._point_response(point, question_count)

    async def set_knowledge_point_status(
        self, point_id: int, data: AdminQuizContentStatusUpdate, *, admin_id: int
    ) -> AdminQuizKnowledgePointResponse:
        async with get_db_ctx() as db:
            point = await self._locked(db, QuizKnowledgePoint, point_id)
            if point is None:
                raise NotFoundException("知识点")
            await self._ensure_library_scope(db, point.library_id)
            self._check_version(point, data.lock_version)
            # quiz023：默认/未分类知识点允许停用/启用（删除前置），删除闸门见 delete。
            if point.status == "deleted":
                raise BusinessException("已删除知识点不可变更状态")
            target = str(data.status)
            if point.status == target:
                raise BusinessException("知识点已经是目标状态")
            if target == "disabled":
                await self._ensure_published_library_remains_usable(
                    db,
                    int(point.library_id),
                    excluded_point_ids={point_id},
                )
            before = self._point_fields(point)
            point.status = target
            point.disabled_at = self._now() if target == "disabled" else None
            point.updated_by = admin_id
            point.lock_version += 1
            self._audit(
                db,
                admin_id=admin_id,
                action=f"knowledge_point.{target}",
                object_type="knowledge_point",
                object_id=point_id,
                before=before,
                after=self._point_fields(point),
                permission="quiz_content_edit",
            )
            await db.commit()
            await db.refresh(point)
            question_count = int(
                (
                    await db.execute(
                        select(func.count()).where(
                            QuizQuestion.knowledge_point_id == point_id,
                            QuizQuestion.status != "deleted",
                        )
                    )
                ).scalar()
                or 0
            )
            return self._point_response(point, question_count)

    async def delete_knowledge_point(
        self, point_id: int, data: AdminQuizKnowledgePointDelete, *, admin_id: int
    ) -> None:
        async with get_db_ctx() as db:
            point = await self._locked(db, QuizKnowledgePoint, point_id)
            if point is None:
                raise NotFoundException("知识点")
            await self._ensure_library_scope(db, point.library_id)
            self._check_version(point, data.lock_version)
            if point.status != "disabled":
                raise BusinessException("只有已停用知识点可以删除")
            question_count = int(
                (
                    await db.execute(
                        select(func.count()).where(
                            QuizQuestion.knowledge_point_id == point_id,
                            QuizQuestion.status != "deleted",
                        )
                    )
                ).scalar()
                or 0
            )
            if question_count and not data.move_questions_to_module:
                raise BusinessException(
                    f"知识点仍有 {question_count} 道题，请先逐项删除，或选择「题目下沉到模块」后删除"
                )
            now = self._now()
            if question_count:
                # quiz023 下沉删除：题目保留在原模块改为直挂，不级联删题。
                rows = (
                    await db.execute(
                        select(QuizQuestion).where(
                            QuizQuestion.knowledge_point_id == point_id,
                            QuizQuestion.status != "deleted",
                        )
                    )
                ).scalars()
                for question in rows:
                    question.knowledge_point_id = None
                    question.import_default_ownership = False
                if point.status == "disabled":
                    await self._ensure_published_library_remains_usable(
                        db,
                        int(point.library_id),
                    )
            before = self._point_fields(point)
            point.status = "deleted"
            point.deleted_at = now
            point.restore_until = now + _RESTORE_WINDOW
            point.updated_by = admin_id
            point.lock_version += 1
            self._audit(
                db,
                admin_id=admin_id,
                action="knowledge_point.delete",
                object_type="knowledge_point",
                object_id=point_id,
                before=before,
                after=self._point_fields(point),
                permission="quiz_content_edit",
            )
            await db.commit()

    async def undo_delete_knowledge_point(
        self, point_id: int, data: AdminQuizVersionRequest, *, admin_id: int
    ) -> AdminQuizKnowledgePointResponse:
        async with get_db_ctx() as db:
            point = await self._locked(db, QuizKnowledgePoint, point_id)
            if point is None:
                raise NotFoundException("知识点")
            await self._ensure_library_scope(db, point.library_id)
            self._check_version(point, data.lock_version)
            now = self._now()
            if point.status != "deleted":
                raise BusinessException("只有已删除知识点可以撤销删除")
            if point.restore_until is None or point.restore_until <= now:
                raise BusinessException("删除已超过 30 天，无法撤销")
            before = self._point_fields(point)
            point.status = "disabled"
            point.deleted_at = None
            point.restore_until = None
            point.updated_by = admin_id
            point.lock_version += 1
            self._audit(
                db,
                admin_id=admin_id,
                action="knowledge_point.undo_delete",
                object_type="knowledge_point",
                object_id=point_id,
                before=before,
                after=self._point_fields(point),
                permission="quiz_content_edit",
            )
            await db.commit()
            await db.refresh(point)
            return self._point_response(point)

    # ── V2 logical questions and immutable revisions ──

    async def list_questions(
        self, query: AdminQuizQuestionQuery
    ) -> PaginatedData[AdminQuizQuestionResponse]:
        async with get_db_ctx() as db:
            stmt = select(QuizQuestion).where(QuizQuestion.library_id.is_not(None))
            scope_clause = library_scope_clause(current_quiz_library_scope(), QuizLibrary)
            if scope_clause is not None:
                stmt = stmt.where(
                    QuizQuestion.library_id.in_(select(QuizLibrary.id).where(scope_clause))
                )
            if not query.include_deleted:
                stmt = stmt.where(QuizQuestion.status != "deleted")
            if query.import_default_ownership is not None:
                stmt = stmt.where(QuizQuestion.import_default_ownership == query.import_default_ownership)
            if query.unavailable_ownership is not None:
                # quiz023：模块直挂即可用（模块须可用），知识点可选须可用。
                usable_modules = select(QuizModule.id).where(
                    QuizModule.library_id == QuizQuestion.library_id,
                    QuizModule.status == "active",
                    QuizModule.system_kind == "none",
                )
                usable_points = select(QuizKnowledgePoint.id).join(
                    QuizModule, QuizModule.id == QuizKnowledgePoint.module_id
                ).where(
                    QuizKnowledgePoint.library_id == QuizQuestion.library_id,
                    QuizModule.library_id == QuizQuestion.library_id,
                    QuizKnowledgePoint.status == "active",
                    QuizModule.status == "active",
                    QuizKnowledgePoint.system_kind == "none",
                    QuizModule.system_kind == "none",
                )
                owned = and_(
                    QuizQuestion.module_id.in_(usable_modules),
                    or_(
                        QuizQuestion.knowledge_point_id.is_(None),
                        QuizQuestion.knowledge_point_id.in_(usable_points),
                    ),
                )
                stmt = stmt.where(~owned if query.unavailable_ownership else owned)
            if query.question_id is not None:
                stmt = stmt.where(QuizQuestion.id == query.question_id)
            if query.library_id is not None:
                stmt = stmt.where(QuizQuestion.library_id == query.library_id)
            if query.module_id is not None:
                # quiz023：模块过滤直查题目 module_id（覆盖直挂题）。
                stmt = stmt.where(QuizQuestion.module_id == query.module_id)
            if query.knowledge_point_id is not None:
                stmt = stmt.where(
                    QuizQuestion.knowledge_point_id == query.knowledge_point_id
                )
            if query.question_type is not None:
                stmt = stmt.where(QuizQuestion.question_type == str(query.question_type))
            if query.status is not None:
                stmt = stmt.where(QuizQuestion.status == str(query.status))
            if query.keyword:
                pattern = f"%{query.keyword.strip()}%"
                stmt = stmt.where(
                    or_(
                        QuizQuestion.question_text.ilike(pattern),
                        QuizQuestion.normalized_question_text.ilike(pattern),
                    )
                )
            total = int(
                (
                    await db.execute(select(func.count()).select_from(stmt.subquery()))
                ).scalar()
                or 0
            )
            questions = list(
                (
                    await db.execute(
                        stmt.order_by(
                            QuizQuestion.updated_at.desc(), QuizQuestion.id.desc()
                        )
                        .offset((query.page - 1) * query.page_size)
                        .limit(query.page_size)
                    )
                ).scalars()
            )
            # A 2000-row page must not issue one revision query per question.
            revision_ids = {revision_id for item in questions
                            for revision_id in (item.current_revision_id, item.pending_revision_id)
                            if revision_id is not None}
            revisions = {
                int(item.id): item for item in (await db.execute(
                    select(QuizQuestionRevision).where(QuizQuestionRevision.id.in_(revision_ids))
                )).scalars()
            } if revision_ids else {}
            return PaginatedData(
                items=[await self._question_response(db, item, revisions) for item in questions],
                total=total,
                page=query.page,
                page_size=query.page_size,
            )

    async def export_questions_csv(self, query: AdminQuizQuestionQuery) -> str:
        """按题库导出题目为导入兼容 CSV（模块、知识点两级；直挂题知识点留空）。"""
        if query.library_id is None:
            raise ValidationException("导出必须指定题库")
        async with get_db_ctx() as db:
            await self._ensure_library_scope(db, query.library_id)
            stmt = select(QuizQuestion).where(
                QuizQuestion.library_id == query.library_id,
            )
            if not query.include_deleted:
                stmt = stmt.where(QuizQuestion.status != "deleted")
            if query.question_id is not None:
                stmt = stmt.where(QuizQuestion.id == query.question_id)
            if query.module_id is not None:
                stmt = stmt.where(QuizQuestion.module_id == query.module_id)
            if query.knowledge_point_id is not None:
                stmt = stmt.where(
                    QuizQuestion.knowledge_point_id == query.knowledge_point_id
                )
            if query.question_type is not None:
                stmt = stmt.where(QuizQuestion.question_type == str(query.question_type))
            if query.status is not None:
                stmt = stmt.where(QuizQuestion.status == str(query.status))
            if query.keyword:
                pattern = f"%{query.keyword.strip()}%"
                stmt = stmt.where(
                    or_(
                        QuizQuestion.question_text.ilike(pattern),
                        QuizQuestion.normalized_question_text.ilike(pattern),
                    )
                )
            questions = list(
                (await db.execute(stmt.order_by(QuizQuestion.id.asc()))).scalars()
            )
            points = {
                int(item.id): item
                for item in (
                    await db.execute(
                        select(QuizKnowledgePoint).where(
                            QuizKnowledgePoint.library_id == query.library_id
                        )
                    )
                ).scalars()
            }
            modules = {
                int(item.id): item
                for item in (
                    await db.execute(
                        select(QuizModule).where(
                            QuizModule.library_id == query.library_id
                        )
                    )
                ).scalars()
            }

        def path_cell(question: QuizQuestion) -> str:
            point = (
                points.get(int(question.knowledge_point_id))
                if question.knowledge_point_id is not None
                else None
            )
            if point is not None:
                module = modules.get(int(point.module_id))
            elif question.module_id is not None:
                module = modules.get(int(question.module_id))
            else:
                module = None
            path = [
                module.name if module is not None else "",
                point.name if point is not None else "",
            ]
            return json.dumps(path, ensure_ascii=False)

        def options_cell(options: dict[str, str] | None) -> str:
            if not options:
                return ""
            ordered = {letter: options[letter] for letter in "ABCD" if letter in options}
            ordered.update(
                {key: value for key, value in options.items() if key not in ordered}
            )
            return json.dumps(ordered, ensure_ascii=False)

        def answer_cell(question_type: str, answer: object) -> str:
            if answer is None:
                return ""
            if isinstance(answer, str):
                return answer
            if (
                question_type == "fill_blank"
                and isinstance(answer, list)
                and answer
                and all(isinstance(group, list) for group in answer)
                and all(
                    candidate.strip()
                    and not any(sep in candidate for sep in (";;", "|"))
                    for group in answer
                    for candidate in group
                )
            ):
                return "|".join(";;".join(group) for group in answer)
            return json.dumps(answer, ensure_ascii=False)

        include_option_images = any(question.option_image_urls for question in questions)
        headers = [
            "category_path",
            "question_type",
            "question_text",
            "options",
            "correct_answer",
            "explanation",
        ]
        if include_option_images:
            headers += [f"option_image_{letter}" for letter in "abcd"]
        rows: list[list[str]] = []
        for question in questions:
            option_images = question.option_image_urls or {}
            row = [
                path_cell(question),
                question.question_type,
                question.question_text,
                options_cell(question.options),
                answer_cell(question.question_type, question.correct_answer),
                question.explanation or "",
            ]
            if include_option_images:
                row += [
                    option_images.get(letter.upper(), "") for letter in "abcd"
                ]
            rows.append(row)
        return export_csv(headers, rows).getvalue()

    _TEMPLATE_TYPE_LABELS: dict[str, str] = {
        "single_choice": "单选题",
        "multiple_choice": "多选题",
        "uncertain_choice": "不定项选择题",
        "judge": "判断题",
        "fill_blank": "填空题",
        "essay": "问答题",
        "matching": "配对题",
        "ordering": "排序题",
    }

    async def export_questions_xlsx(self, query: AdminQuizQuestionQuery) -> bytes:
        """按甲方《试题导入模板》13 列格式导出，可直接回导。"""
        from openpyxl import Workbook

        if query.library_id is None:
            raise ValidationException("导出必须指定题库")
        async with get_db_ctx() as db:
            await self._ensure_library_scope(db, query.library_id)
            stmt = select(QuizQuestion).where(
                QuizQuestion.library_id == query.library_id,
            )
            if not query.include_deleted:
                stmt = stmt.where(QuizQuestion.status != "deleted")
            if query.question_id is not None:
                stmt = stmt.where(QuizQuestion.id == query.question_id)
            if query.module_id is not None:
                stmt = stmt.where(QuizQuestion.module_id == query.module_id)
            if query.knowledge_point_id is not None:
                stmt = stmt.where(
                    QuizQuestion.knowledge_point_id == query.knowledge_point_id
                )
            if query.question_type is not None:
                stmt = stmt.where(QuizQuestion.question_type == str(query.question_type))
            if query.status is not None:
                stmt = stmt.where(QuizQuestion.status == str(query.status))
            if query.keyword:
                pattern = f"%{query.keyword.strip()}%"
                stmt = stmt.where(
                    or_(
                        QuizQuestion.question_text.ilike(pattern),
                        QuizQuestion.normalized_question_text.ilike(pattern),
                    )
                )
            questions = list(
                (await db.execute(stmt.order_by(QuizQuestion.id.asc()))).scalars()
            )
            points = {
                int(item.id): item
                for item in (
                    await db.execute(
                        select(QuizKnowledgePoint).where(
                            QuizKnowledgePoint.library_id == query.library_id
                        )
                    )
                ).scalars()
            }
            modules = {
                int(item.id): item
                for item in (
                    await db.execute(
                        select(QuizModule).where(
                            QuizModule.library_id == query.library_id
                        )
                    )
                ).scalars()
            }

        def category_path(question: QuizQuestion) -> str:
            point = (
                points.get(int(question.knowledge_point_id))
                if question.knowledge_point_id is not None
                else None
            )
            if point is not None:
                module = modules.get(int(point.module_id))
            elif question.module_id is not None:
                module = modules.get(int(question.module_id))
            else:
                module = None
            names = [
                module.name if module is not None else "",
                point.name if point is not None else "",
            ]
            return "/".join(name for name in names if name)

        def option_cells(question: QuizQuestion) -> list[str]:
            qtype = question.question_type
            if qtype == "judge":
                return ["对", "错"]
            if qtype == "essay":
                return []
            if qtype == "fill_blank":
                answer = question.correct_answer
                groups = answer if isinstance(answer, list) else []
                return [
                    "|".join(
                        candidate
                        for candidate in (group if isinstance(group, list) else [group])
                        if isinstance(candidate, str)
                    )
                    for group in groups
                ]
            if qtype == "matching":
                answer = question.correct_answer
                rights = answer if isinstance(answer, list) else []
                return [
                    f"{left} -> {rights[index] if index < len(rights) else ''}"
                    for index, left in enumerate((question.options or {}).values())
                ]
            return list((question.options or {}).values())

        def answer_cell(question: QuizQuestion) -> str:
            qtype = question.question_type
            answer = question.correct_answer
            if qtype in ("single_choice", "judge", "essay", "fill_blank"):
                return answer if isinstance(answer, str) else ""
            keys: list[str] = []
            if qtype in ("multiple_choice", "uncertain_choice"):
                keys = [str(item) for item in answer] if isinstance(answer, list) else []
            elif qtype == "ordering":
                if isinstance(answer, list) and question.options:
                    by_text = {text: key for key, text in question.options.items()}
                    keys = [by_text.get(str(item), "") for item in answer]
            elif qtype == "matching":
                # Exported pairing cells already carry the correct right side in
                # column order, so the reference letters are the identity map.
                count = len(question.options or {})
                keys = [chr(ord("A") + index) for index in range(count)]
            return "".join(keys)

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "试题导入"
        sheet.append([
            "题目（必填）", "题型（必填）", "选项A（必填）", "选项B（必填）",
            "选项C", "选项D", "选项E", "选项F", "选项G", "选项H", "正确答案（必填）",
            "解析", "分数（必填）", "分类（必填）", "标签",
        ])
        for question in questions:
            cells = option_cells(question)
            cells += [""] * (8 - len(cells))
            score = question.score
            sheet.append([
                question.question_text,
                self._TEMPLATE_TYPE_LABELS.get(
                    question.question_type, question.question_type
                ),
                cells[0], cells[1], cells[2], cells[3],
                cells[4], cells[5], cells[6], cells[7],
                answer_cell(question),
                question.explanation or "",
                float(score) if score is not None else None,
                category_path(question),
                ",".join(question.tags or []),
            ])
        buffer = io.BytesIO()
        workbook.save(buffer)
        return buffer.getvalue()

    async def get_question(self, question_id: int) -> AdminQuizQuestionResponse:
        async with get_db_ctx() as db:
            question = await db.get(QuizQuestion, question_id)
            if question is None or question.library_id is None:
                raise NotFoundException("题目")
            ensure_library_in_scope(
                current_quiz_library_scope(),
                await self._locked(db, QuizLibrary, question.library_id),
            )
            return await self._question_response(db, question)

    async def list_question_revisions(
        self, question_id: int
    ) -> list[AdminQuizQuestionRevisionResponse]:
        async with get_db_ctx() as db:
            question = await db.get(QuizQuestion, question_id)
            if question is None or question.library_id is None:
                raise NotFoundException("题目")
            ensure_library_in_scope(
                current_quiz_library_scope(),
                await self._locked(db, QuizLibrary, question.library_id),
            )
            revisions = list(
                (
                    await db.execute(
                        select(QuizQuestionRevision)
                        .where(QuizQuestionRevision.question_id == question_id)
                        .order_by(QuizQuestionRevision.revision_no.desc())
                    )
                ).scalars()
            )
            return [self._revision_response(item) for item in revisions]

    async def create_question(
        self, data: AdminQuizQuestionCreate, *, admin_id: int
    ) -> AdminQuizQuestionResponse:
        if data.category_id is not None:
            raise ValidationException("V2 题目不能挂在旧分类上")
        normalized = self._normalize_question(
            question_type=data.question_type,
            question_text=data.question_text,
            options=data.options,
            correct_answer=data.correct_answer,
            explanation=data.explanation,
            image_urls=data.image_urls,
            option_image_urls=data.option_image_urls,
            require_publishable=False,
            score=data.score,
            tags=data.tags,
        )
        async with get_db_ctx() as db:
            # quiz023：知识点或模块二选一，直挂模块的题目无知识点。
            if data.knowledge_point_id is not None:
                library, _module, point = await self._active_point(
                    db, data.knowledge_point_id
                )
                module_id = int(point.module_id)
                knowledge_point_id: int | None = int(point.id)
            else:
                library, module = await self._active_module(
                    db, int(data.module_id)
                )
                module_id = int(module.id)
                knowledge_point_id = None
            # 同库题干唯一性已随 quiz017 降级索引废除（2026-10-24 产品决策：同题干多版本共存）。
            question = QuizQuestion(
                library_id=library.id,
                knowledge_point_id=knowledge_point_id,
                module_id=module_id,
                category_id=None,
                question_type=normalized.question_type.value,
                status="draft",
                question_text=normalized.question_text,
                normalized_question_text=normalized.normalized_question_text,
                question_text_hash=normalized.question_text_hash,
                options=normalized.options,
                correct_answer=normalized.correct_answer,
                explanation=normalized.explanation,
                image_urls=normalized.image_urls,
                score=normalized.score,
                tags=normalized.tags,
                ever_published=False,
                stem_reserved=True,
                lock_version=1,
                created_by=admin_id,
                updated_by=admin_id,
            )
            db.add(question)
            try:
                await db.flush()
                revision = self._new_revision(
                    question,
                    normalized,
                    revision_no=1,
                    status="draft",
                    admin_id=admin_id,
                )
                db.add(revision)
                await db.flush()
                question.pending_revision_id = revision.id
                self._audit(
                    db,
                    admin_id=admin_id,
                    action="question.create",
                    object_type="question",
                    object_id=int(question.id),
                    before={},
                    after=self._question_fields(question),
                    permission="quiz_content_edit",
                )
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise ValidationException("同一题库内规范化题干不能重复") from exc
            await db.refresh(question)
            return await self._question_response(db, question)

    async def update_question(
        self,
        question_id: int,
        data: AdminQuizQuestionUpdate,
        *,
        admin_id: int,
    ) -> AdminQuizQuestionResponse:
        async with get_db_ctx() as db:
            question = await self._locked(db, QuizQuestion, question_id)
            if question is None or question.library_id is None:
                raise NotFoundException("题目")
            ensure_library_in_scope(
                current_quiz_library_scope(),
                await self._locked(db, QuizLibrary, question.library_id),
            )
            self._check_version(question, data.lock_version)
            if question.status == "deleted":
                raise BusinessException("已删除题目不可编辑")
            if data.category_id is not None:
                raise ValidationException("V2 题目不能移动到旧分类")
            target_point = None
            target_module_id: int | None = None
            if data.knowledge_point_id is not None:
                target_library, _module, target_point = await self._active_point(
                    db, data.knowledge_point_id
                )
                if int(target_library.id) != int(question.library_id):
                    raise BusinessException("题目只能在同一题库内移动")
                target_module_id = int(target_point.module_id)
            elif data.module_id is not None:
                # quiz023：移动到模块直挂（知识点置空）。
                target_library, target_module = await self._active_module(
                    db, int(data.module_id)
                )
                if int(target_library.id) != int(question.library_id):
                    raise BusinessException("题目只能在同一题库内移动")
                target_module_id = int(target_module.id)
            fields = data.model_fields_set - {
                "lock_version",
                "category_id",
                "knowledge_point_id",
                "module_id",
            }
            # score/tags are question-level metadata without revision snapshots:
            # editing them alone must not spawn a new revision.
            meta_fields = fields & {"score", "tags"}
            content_fields = fields - meta_fields
            content_changed = bool(content_fields)
            base_revision = None
            if question.pending_revision_id is not None:
                base_revision = await db.get(
                    QuizQuestionRevision, question.pending_revision_id
                )
            if base_revision is None and question.current_revision_id is not None:
                base_revision = await db.get(
                    QuizQuestionRevision, question.current_revision_id
                )
            source = base_revision or question
            normalized = self._normalize_question(
                question_type=(
                    data.question_type if "question_type" in content_fields else source.question_type
                ),
                question_text=(
                    data.question_text if "question_text" in content_fields else source.question_text
                ),
                options=data.options if "options" in content_fields else source.options,
                correct_answer=(
                    data.correct_answer
                    if "correct_answer" in content_fields
                    else source.correct_answer
                ),
                explanation=(
                    data.explanation if "explanation" in content_fields else source.explanation
                ),
                image_urls=(
                    data.image_urls if "image_urls" in content_fields else source.image_urls
                ),
                option_image_urls=(
                    data.option_image_urls
                    if "option_image_urls" in content_fields
                    else source.option_image_urls
                ),
                require_publishable=bool(question.ever_published),
            )
            before = self._question_fields(question)
            if target_point is not None:
                question.knowledge_point_id = target_point.id
                question.module_id = int(target_point.module_id)
                question.import_default_ownership = False
            elif target_module_id is not None:
                question.knowledge_point_id = None
                question.module_id = target_module_id
                question.import_default_ownership = False
            if "score" in meta_fields:
                question.score = normalized.score
            if "tags" in meta_fields:
                question.tags = normalized.tags
            if content_changed:
                next_no = int(
                    (
                        await db.execute(
                            select(func.max(QuizQuestionRevision.revision_no)).where(
                                QuizQuestionRevision.question_id == question.id
                            )
                        )
                    ).scalar()
                    or 0
                ) + 1
                old_pending = None
                if question.pending_revision_id is not None:
                    old_pending = await db.get(
                        QuizQuestionRevision, question.pending_revision_id
                    )
                    if old_pending is not None:
                        old_pending.status = "discarded"
                        # Release the partial unique index before inserting the
                        # replacement draft revision.
                        await db.flush()
                revision = self._new_revision(
                    question,
                    normalized,
                    revision_no=next_no,
                    status="draft",
                    admin_id=admin_id,
                )
                db.add(revision)
                await db.flush()
                question.pending_revision_id = revision.id
                # Drafts have no public version, so their working projection may
                # track the new immutable draft. Published/disabled projections
                # stay pinned to the current published revision until publish.
                if not question.ever_published:
                    self._apply_content(question, normalized)
            question.updated_by = admin_id
            question.lock_version += 1
            self._audit(
                db,
                admin_id=admin_id,
                action="question.update",
                object_type="question",
                object_id=question_id,
                before=before,
                after=self._question_fields(question),
                permission="quiz_content_edit",
            )
            try:
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise ValidationException("同一题库内规范化题干不能重复") from exc
            await db.refresh(question)
            return await self._question_response(db, question)

    async def publish_question_revision(
        self, question_id: int, data: AdminQuizVersionRequest, *, admin_id: int
    ) -> AdminQuizQuestionResponse:
        async with get_db_ctx() as db:
            question = await self._locked(db, QuizQuestion, question_id)
            if question is None or question.library_id is None:
                raise NotFoundException("题目")
            self._check_version(question, data.lock_version)
            if question.status == "deleted":
                raise BusinessException("已删除题目不可发布版本")
            if question.pending_revision_id is None:
                raise BusinessException("题目没有待发布版本")
            # quiz023：位置校验按题目归属二选一（知识点 / 模块直挂）。
            if question.knowledge_point_id is not None:
                library, _module, point = await self._active_point(
                    db, int(question.knowledge_point_id)
                )
                if int(library.id) != int(question.library_id) or int(point.id) != int(
                    question.knowledge_point_id
                ):
                    raise BusinessException("题目归属无效")
            else:
                library, _module = await self._active_module(
                    db, int(question.module_id)
                )
            pending = await db.get(
                QuizQuestionRevision, question.pending_revision_id
            )
            if pending is None or pending.status != "draft":
                raise ConflictException(self._CONFLICT)
            normalized = self._normalize_question(
                question_type=pending.question_type,
                question_text=pending.question_text,
                options=pending.options,
                correct_answer=pending.correct_answer,
                explanation=pending.explanation,
                image_urls=pending.image_urls,
                option_image_urls=pending.option_image_urls,
                require_publishable=True,
            )
            before = self._question_fields(question)
            now = self._now()
            if question.current_revision_id is not None:
                current = await db.get(
                    QuizQuestionRevision, question.current_revision_id
                )
                if current is not None and current.status == "published":
                    current.status = "superseded"
            pending.status = "published"
            pending.published_at = now
            question.current_revision_id = pending.id
            question.pending_revision_id = None
            self._apply_content(question, normalized)
            if not question.ever_published:
                question.status = "published"
                question.ever_published = True
                question.published_at = now
                question.disabled_at = None
            # Publishing a new version of a disabled question intentionally
            # keeps the logical question disabled.
            question.updated_by = admin_id
            question.lock_version += 1
            self._audit(
                db,
                admin_id=admin_id,
                action="question.revision.publish",
                object_type="question",
                object_id=question_id,
                before=before,
                after=self._question_fields(question),
                permission="quiz_content_publish",
            )
            await db.commit()
            await db.refresh(question)
            return await self._question_response(db, question)

    async def transition_question(
        self,
        question_id: int,
        data: AdminQuizVersionRequest,
        action: str,
        *,
        admin_id: int,
    ) -> AdminQuizQuestionResponse:
        async with get_db_ctx() as db:
            question = await self._locked(db, QuizQuestion, question_id)
            if question is None or question.library_id is None:
                raise NotFoundException("题目")
            ensure_library_in_scope(
                current_quiz_library_scope(),
                await self._locked(db, QuizLibrary, question.library_id),
            )
            self._check_version(question, data.lock_version)
            now = self._now()
            before = self._question_fields(question)
            if action == "disable":
                if question.status != "published":
                    raise BusinessException("仅已发布题目可以停用")
                await self._ensure_published_library_remains_usable(
                    db,
                    int(question.library_id),
                    excluded_question_ids={question_id},
                )
                question.status = "disabled"
                question.disabled_at = now
            elif action == "restore":
                if question.status != "disabled":
                    raise BusinessException("仅已停用题目可以恢复")
                # quiz023：按题目归属二选一校验位置。
                if question.knowledge_point_id is not None:
                    await self._active_point(db, int(question.knowledge_point_id))
                else:
                    await self._active_module(db, int(question.module_id))
                question.status = "published"
                # Preserve disabled_at as historical metadata, matching the
                # database lifecycle rule and legacy behavior.
            elif action == "delete":
                if question.status == "draft" and not question.ever_published:
                    question.status = "deleted"
                elif question.status != "disabled":
                    raise BusinessException("已发布题目必须先停用后删除")
                else:
                    question.status = "deleted"
                question.deleted_at = now
                question.restore_until = now + _RESTORE_WINDOW
            elif action == "undo_delete":
                if question.status != "deleted":
                    raise BusinessException("仅已删除题目可以撤销删除")
                if question.restore_until is None or question.restore_until <= now:
                    raise BusinessException("删除已超过 30 天，无法撤销")
                question.status = "disabled" if question.ever_published else "draft"
                question.deleted_at = None
                question.restore_until = None
                if not question.ever_published:
                    question.disabled_at = None
            else:
                raise BusinessException("不支持的题目状态操作")
            question.updated_by = admin_id
            question.lock_version += 1
            self._audit(
                db,
                admin_id=admin_id,
                action=f"question.{action}",
                object_type="question",
                object_id=question_id,
                before=before,
                after=self._question_fields(question),
                permission=(
                    "quiz_content_publish"
                    if action in {"disable", "restore"}
                    else "quiz_content_edit"
                ),
            )
            await db.commit()
            await db.refresh(question)
            return await self._question_response(db, question)

    async def batch_transition_questions(
        self,
        data: AdminQuizBatchRequest,
        action: str,
        *,
        admin_id: int,
        _db=None,
    ) -> AdminQuizBatchResponse:
        """Atomically publish pending revisions or disable V2 questions."""

        errors: list[AdminQuizBatchItemError] = []
        async with self._database(_db) as db:
            questions: dict[int, QuizQuestion] = {}
            pending_revisions: dict[int, QuizQuestionRevision] = {}
            for item in data.items:
                question = await self._locked(db, QuizQuestion, item.question_id)
                if question is None or question.library_id is None:
                    errors.append(AdminQuizBatchItemError(question_id=item.question_id, code=40300, field=None, message="V2 题目不存在"))
                    continue
                if not await self._library_in_scope(db, question.library_id):
                    errors.append(AdminQuizBatchItemError(question_id=item.question_id, code=40300, field=None, message="缺少该题库的管理权限"))
                    continue
                questions[item.question_id] = question
                if int(question.lock_version) != item.lock_version:
                    errors.append(AdminQuizBatchItemError(question_id=item.question_id, code=40201, field="lock_version", message=self._CONFLICT))
                    continue
                if action == "publish":
                    if item.revision_id is not None and question.pending_revision_id != item.revision_id:
                        errors.append(AdminQuizBatchItemError(question_id=item.question_id, code=40201, field="pending_revision_id", message="待发布修订已变化，请重新检查"))
                        continue
                    if question.status == "deleted":
                        errors.append(AdminQuizBatchItemError(question_id=item.question_id, code=40200, field="status", message="已删除题目不可发布版本"))
                        continue
                    if question.pending_revision_id is None:
                        errors.append(AdminQuizBatchItemError(question_id=item.question_id, code=40200, field="pending_revision_id", message="题目没有待发布版本"))
                        continue
                    try:
                        # quiz023：按题目归属二选一校验位置（知识点 / 模块直挂）。
                        if question.knowledge_point_id is not None:
                            library, _module, point = await self._active_point(db, int(question.knowledge_point_id))
                            location_field = "knowledge_point_id"
                            location_valid = (
                                int(library.id) == int(question.library_id)
                                and int(point.id) == int(question.knowledge_point_id)
                            )
                        else:
                            library, _module = await self._active_module(db, int(question.module_id))
                            location_field = "module_id"
                            location_valid = int(library.id) == int(question.library_id)
                    except (BusinessException, NotFoundException) as exc:
                        errors.append(AdminQuizBatchItemError(question_id=item.question_id, code=40200, field="knowledge_point_id", message=exc.message))
                        continue
                    if not location_valid:
                        errors.append(AdminQuizBatchItemError(question_id=item.question_id, code=40200, field=location_field, message="题目归属无效"))
                        continue
                    pending = await db.get(QuizQuestionRevision, question.pending_revision_id)
                    if pending is None or pending.status != "draft":
                        errors.append(AdminQuizBatchItemError(question_id=item.question_id, code=40201, field="pending_revision_id", message=self._CONFLICT))
                        continue
                    try:
                        normalized = self._normalize_question(
                            question_type=pending.question_type,
                            question_text=pending.question_text,
                            options=pending.options,
                            correct_answer=pending.correct_answer,
                            explanation=pending.explanation,
                                                            option_image_urls=pending.option_image_urls,
                            image_urls=pending.image_urls,
                            require_publishable=True,
                        )
                    except ValidationException as exc:
                        errors.append(AdminQuizBatchItemError(question_id=item.question_id, code=40001, field=None, message=exc.message))
                        continue
                    pending_revisions[item.question_id] = pending
                elif action == "disable" and question.status != "published":
                    errors.append(AdminQuizBatchItemError(question_id=item.question_id, code=40200, field="status", message="仅已发布题目可以停用"))
            if errors:
                if _db is None:
                    await db.rollback()
                return AdminQuizBatchResponse(succeeded=False, updated_count=0, errors=errors)

            if action == "disable":
                by_library: dict[int, set[int]] = {}
                for question_id, question in questions.items():
                    by_library.setdefault(int(question.library_id), set()).add(
                        question_id
                    )
                for library_id in sorted(by_library):
                    try:
                        await self._ensure_published_library_remains_usable(
                            db,
                            library_id,
                            excluded_question_ids=by_library[library_id],
                        )
                    except BusinessException as exc:
                        errors.extend(
                            AdminQuizBatchItemError(
                                question_id=question_id,
                                code=40200,
                                field="status",
                                message=exc.message,
                            )
                            for question_id in sorted(by_library[library_id])
                        )
                if errors:
                    if _db is None:
                        await db.rollback()
                    return AdminQuizBatchResponse(
                        succeeded=False, updated_count=0, errors=errors
                    )

            now = self._now()
            for question_id, question in questions.items():
                before = self._question_fields(question)
                if action == "publish":
                    pending = pending_revisions[question_id]
                    if question.current_revision_id is not None:
                        current = await db.get(QuizQuestionRevision, question.current_revision_id)
                        if current is not None and current.status == "published":
                            current.status = "superseded"
                    pending.status = "published"
                    pending.published_at = now
                    question.current_revision_id = pending.id
                    question.pending_revision_id = None
                    normalized = self._normalize_question(
                        question_type=pending.question_type,
                        question_text=pending.question_text,
                        options=pending.options,
                        correct_answer=pending.correct_answer,
                                                              option_image_urls=pending.option_image_urls,
                        explanation=pending.explanation,
                        image_urls=pending.image_urls,
                        require_publishable=True,
                    )
                    self._apply_content(question, normalized)
                    if not question.ever_published:
                        question.status = "published"
                        question.ever_published = True
                        question.published_at = now
                        question.disabled_at = None
                else:
                    question.status = "disabled"
                    question.disabled_at = now
                question.updated_by = admin_id
                question.lock_version += 1
                self._audit(
                    db,
                    admin_id=admin_id,
                    action=f"question.batch_{action}",
                    object_type="question",
                    object_id=question_id,
                    before=before,
                    after=self._question_fields(question),
                    permission="quiz_content_publish",
                )
            if _db is None:
                await db.commit()
            return AdminQuizBatchResponse(succeeded=True, updated_count=len(questions), errors=[])

    async def batch_delete_questions(
        self,
        data: AdminQuizBatchRequest,
        *,
        admin_id: int,
    ) -> AdminQuizBatchResponse:
        """勾选批量删除：草稿/已停用直接删，已发布题自动先停用再删（决策 2）。

        全部进回收站（30 自然日倒计时）；已发布题库守住「至少保留一条
        模块→知识点→已发布题」的可用路径，删到最后一条会被逐项拒绝。
        """
        errors: list[AdminQuizBatchItemError] = []
        deleted_count = 0
        async with get_db_ctx() as db:
            now = self._now()
            for item in data.items:
                question = await self._locked(db, QuizQuestion, item.question_id)
                if question is None or question.library_id is None:
                    errors.append(
                        AdminQuizBatchItemError(
                            question_id=item.question_id, code=40300,
                            field=None, message="V2 题目不存在",
                        )
                    )
                    continue
                if not await self._library_in_scope(db, question.library_id):
                    errors.append(
                        AdminQuizBatchItemError(
                            question_id=item.question_id, code=40300,
                            field=None, message="缺少该题库的管理权限",
                        )
                    )
                    continue
                if question.status == "deleted":
                    errors.append(
                        AdminQuizBatchItemError(
                            question_id=item.question_id, code=40200,
                            field="status", message="题目已在回收站",
                        )
                    )
                    continue
                if int(question.lock_version) != item.lock_version:
                    errors.append(
                        AdminQuizBatchItemError(
                            question_id=item.question_id, code=40201,
                            field="lock_version", message=self._CONFLICT,
                        )
                    )
                    continue
                try:
                    await self._delete_question_row(
                        db, question, now=now, admin_id=admin_id
                    )
                except (BusinessException, NotFoundException) as exc:
                    errors.append(
                        AdminQuizBatchItemError(
                            question_id=item.question_id, code=40200,
                            field="status", message=exc.message,
                        )
                    )
                    continue
                deleted_count += 1
            await db.commit()
        return AdminQuizBatchResponse(
            succeeded=not errors, updated_count=deleted_count, errors=errors
        )

    async def delete_questions_by_scope(
        self,
        *,
        library_id: int | None = None,
        module_id: int | None = None,
        knowledge_point_id: int | None = None,
        admin_id: int,
    ) -> AdminQuizBatchResponse:
        """按范围一键清空：知识点 / 模块 / 题库三级（决策 8）。

        题库范围要求题库未发布（已发布请先停用题库）；模块/知识点范围沿用
        单题守卫（已发布题库需保留至少一条可用路径），无法删的逐项进 errors。
        """
        if sum(bool(v) for v in (library_id, module_id, knowledge_point_id)) != 1:
            raise BusinessException("必须且只能指定一个清空范围")
        errors: list[AdminQuizBatchItemError] = []
        deleted_count = 0
        async with get_db_ctx() as db:
            now = self._now()
            if library_id is not None:
                library = await self._locked(db, QuizLibrary, library_id)
                if library is None:
                    raise NotFoundException("题库")
                ensure_library_in_scope(current_quiz_library_scope(), library)
                if library.status == "published":
                    raise BusinessException("题库已发布，请先停用题库再一键清空")
                rows = (
                    await db.execute(
                        select(QuizQuestion)
                        .where(
                            QuizQuestion.library_id == library_id,
                            QuizQuestion.status != "deleted",
                        )
                        .with_for_update()
                        .order_by(QuizQuestion.id)
                    )
                ).scalars().all()
            elif module_id is not None:
                module = await self._locked(db, QuizModule, module_id)
                if module is None:
                    raise NotFoundException("模块")
                await self._ensure_library_scope(db, module.library_id)
                # quiz023：直查题目 module_id，覆盖模块直挂题。
                rows = (
                    await db.execute(
                        select(QuizQuestion)
                        .where(
                            QuizQuestion.module_id == module_id,
                            QuizQuestion.status != "deleted",
                        )
                        .with_for_update()
                        .order_by(QuizQuestion.id)
                    )
                ).scalars().all()
            else:
                point = await self._locked(db, QuizKnowledgePoint, knowledge_point_id)
                if point is None:
                    raise NotFoundException("知识点")
                await self._ensure_library_scope(db, point.library_id)
                rows = (
                    await db.execute(
                        select(QuizQuestion)
                        .where(
                            QuizQuestion.knowledge_point_id == knowledge_point_id,
                            QuizQuestion.status != "deleted",
                        )
                        .with_for_update()
                        .order_by(QuizQuestion.id)
                    )
                ).scalars().all()
            for question in rows:
                try:
                    await self._delete_question_row(
                        db, question, now=now, admin_id=admin_id
                    )
                except (BusinessException, NotFoundException) as exc:
                    errors.append(
                        AdminQuizBatchItemError(
                            question_id=int(question.id), code=40200,
                            field="status", message=exc.message,
                        )
                    )
                    continue
                deleted_count += 1
            await db.commit()
        return AdminQuizBatchResponse(
            succeeded=not errors, updated_count=deleted_count, errors=errors
        )

    async def _delete_question_row(
        self, db, question: QuizQuestion, *, now, admin_id: int
    ) -> None:
        """单题软删入回收站；已发布题先停用。调用方负责逐题捕获业务异常。"""
        before = self._question_fields(question)
        if question.status == "published":
            await self._ensure_published_library_remains_usable(
                db,
                int(question.library_id),
                excluded_question_ids={int(question.id)},
            )
            question.status = "disabled"
            question.disabled_at = now
        question.status = "deleted"
        question.deleted_at = now
        question.restore_until = now + _RESTORE_WINDOW
        question.updated_by = admin_id
        question.lock_version += 1
        self._audit(
            db,
            admin_id=admin_id,
            action="question.delete",
            object_type="question",
            object_id=int(question.id),
            before=before,
            after=self._question_fields(question),
            permission="quiz_content_edit",
        )

    async def is_v2_question(self, question_id: int) -> bool:
        async with get_db_ctx() as db:
            return (
                await db.execute(
                    select(QuizQuestion.id).where(
                        QuizQuestion.id == question_id,
                        QuizQuestion.library_id.is_not(None),
                    )
                )
            ).scalar_one_or_none() is not None

    async def migration_report(self) -> AdminQuizMigrationReportResponse:
        if current_quiz_library_scope() is not QuizLibraryScope.ALL:
            raise ForbiddenException("仅同时管理全部题库的管理员可查看迁移报告")
        async with get_db_ctx() as db:
            libraries = list((await db.execute(select(QuizLibrary))).scalars())
            issues = list(
                (
                    await db.execute(
                        select(QuizMigrationIssue)
                        .where(QuizMigrationIssue.status == "open")
                        .order_by(
                            QuizMigrationIssue.library_id.asc(),
                            QuizMigrationIssue.id.asc(),
                        )
                    )
                ).scalars()
            )
            category_count = int(
                (
                    await db.execute(
                        select(func.count()).where(
                            QuizLegacyMigrationMap.legacy_object_type == "category"
                        )
                    )
                ).scalar()
                or 0
            )
            question_count = int(
                (
                    await db.execute(
                        select(func.count()).where(
                            QuizLegacyMigrationMap.legacy_object_type == "question"
                        )
                    )
                ).scalar()
                or 0
            )
            return AdminQuizMigrationReportResponse(
                generated_at=self._now(),
                library_count=len(libraries),
                ready_library_count=sum(
                    1 for item in libraries if item.migration_state == "ready"
                ),
                pending_library_count=sum(
                    1 for item in libraries if item.migration_state != "ready"
                ),
                open_blocking_issue_count=sum(
                    1 for item in issues if item.severity == "blocking"
                ),
                mapped_category_count=category_count,
                mapped_question_count=question_count,
                issues=[
                    AdminQuizMigrationIssueResponse.model_validate(item)
                    for item in issues
                ],
            )
