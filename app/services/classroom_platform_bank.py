"""课堂组卷使用的平台题库只读视图。

教师只需要 ``classroom:manage`` 即可给课堂测验选题，因此不能直接复用带
``quiz:list`` 权限和管理员题库范围控制的题库管理接口。这里只暴露已发布
题库中当前可进入练习池的题目，并且只读。
"""

from decimal import Decimal

from sqlalchemy import func, select

from app.adapter.database import get_db_ctx
from app.domain.community.src.index import (
    QuizKnowledgePoint,
    QuizLibrary,
    QuizModule,
    QuizQuestion,
    QuizQuestionRevision,
)
from app.port.exceptions import NotFoundException, ValidationException
from app.services.quiz_image_upload import sign_quiz_media_map, sign_quiz_media_urls
from app.services.quiz_question_pool import practice_pool


PLATFORM_QUESTION_TYPES = {
    "single_choice",
    "multiple_choice",
    "uncertain_choice",
    "judge",
    "fill_blank",
    "essay",
    "matching",
    "ordering",
}


def platform_question_score(question: QuizQuestion) -> Decimal:
    """平台题留空分值时，考试/课堂均按 1 分计。"""
    return (
        Decimal(str(question.score))
        if question.score is not None
        else Decimal("1")
    ).quantize(Decimal("0.1"))


def platform_snapshot_fields(
    question: QuizQuestion, revision: QuizQuestionRevision
) -> dict:
    options = dict(sorted((revision.options or {}).items()))
    option_images = dict(sorted((getattr(revision, "option_image_urls", None) or {}).items()))
    return {
        "library_id": int(question.library_id) if question.library_id is not None else None,
        "module_id": int(question.module_id) if question.module_id is not None else None,
        "knowledge_point_id": (
            int(question.knowledge_point_id)
            if question.knowledge_point_id is not None
            else None
        ),
        "source_question_id": int(question.id),
        "source_revision_id": int(revision.id),
        "question_type": revision.question_type,
        "question_text": revision.question_text,
        "options": options,
        "option_image_urls": option_images,
        "correct_answer": revision.correct_answer,
        "explanation": revision.explanation or "",
        "image_urls": list(revision.image_urls or []),
        "score": platform_question_score(question),
    }


def signed_snapshot_images(snapshot: dict) -> dict:
    """展示时给题库图片重新签名；快照本身只保存原始对象键/URL。"""
    return {
        **snapshot,
        "image_urls": sign_quiz_media_urls(list(snapshot.get("image_urls") or [])),
        "option_image_urls": sign_quiz_media_map(
            dict(snapshot.get("option_image_urls") or {})
        ),
    }


class ClassroomPlatformBankService:
    """按课堂组卷需要读取平台题库；不暴露草稿、停用或无归属题目。"""

    @staticmethod
    def _published_library_clause():
        return (
            QuizLibrary.status == "published",
            QuizLibrary.system_kind == "none",
            QuizLibrary.deleted_at.is_(None),
        )

    async def _published_library(self, db, library_id: int) -> QuizLibrary:
        library = (
            await db.execute(
                select(QuizLibrary).where(
                    QuizLibrary.id == library_id,
                    *self._published_library_clause(),
                )
            )
        ).scalar_one_or_none()
        if library is None:
            raise NotFoundException("平台题库")
        return library

    async def list_libraries(self) -> list[dict]:
        async with get_db_ctx() as db:
            libraries = list(
                (
                    await db.execute(
                        select(QuizLibrary)
                        .where(*self._published_library_clause())
                        .order_by(QuizLibrary.sort_order.asc(), QuizLibrary.id.asc())
                    )
                ).scalars()
            )
            ids = [int(item.id) for item in libraries]
            counts: dict[int, int] = {}
            if ids:
                rows = await db.execute(
                    practice_pool(select(QuizQuestion.library_id, func.count(QuizQuestion.id)))
                    .where(QuizQuestion.library_id.in_(ids))
                    .group_by(QuizQuestion.library_id)
                )
                counts = {int(library_id): int(count) for library_id, count in rows.all()}
            return [
                {
                    "id": int(item.id),
                    "name": item.name,
                    "question_count": counts.get(int(item.id), 0),
                }
                for item in libraries
                if counts.get(int(item.id), 0) > 0
            ]

    async def get_content_tree(self, library_id: int) -> dict:
        async with get_db_ctx() as db:
            await self._published_library(db, library_id)
            modules = list(
                (
                    await db.execute(
                        select(QuizModule)
                        .where(
                            QuizModule.library_id == library_id,
                            QuizModule.status == "active",
                            QuizModule.system_kind == "none",
                        )
                        .order_by(QuizModule.sort_order.asc(), QuizModule.id.asc())
                    )
                ).scalars()
            )
            module_ids = [int(item.id) for item in modules]
            points = []
            if module_ids:
                points = list(
                    (
                        await db.execute(
                            select(QuizKnowledgePoint)
                            .where(
                                QuizKnowledgePoint.module_id.in_(module_ids),
                                QuizKnowledgePoint.library_id == library_id,
                                QuizKnowledgePoint.status == "active",
                                QuizKnowledgePoint.system_kind == "none",
                            )
                            .order_by(
                                QuizKnowledgePoint.sort_order.asc(),
                                QuizKnowledgePoint.id.asc(),
                            )
                        )
                    ).scalars()
                )
            return {
                "library_id": library_id,
                "modules": [{"id": int(item.id), "name": item.name} for item in modules],
                "knowledge_points": [
                    {
                        "id": int(item.id),
                        "module_id": int(item.module_id),
                        "name": item.name,
                    }
                    for item in points
                ],
            }

    async def list_questions(
        self,
        *,
        library_id: int,
        module_id: int | None = None,
        knowledge_point_id: int | None = None,
        question_type: str | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict:
        if question_type is not None and question_type not in PLATFORM_QUESTION_TYPES:
            raise ValidationException("题型无效")
        async with get_db_ctx() as db:
            await self._published_library(db, library_id)
            filters = [QuizQuestion.library_id == library_id]
            if module_id is not None:
                filters.append(QuizQuestion.module_id == module_id)
            if knowledge_point_id is not None:
                filters.append(QuizQuestion.knowledge_point_id == knowledge_point_id)
            if question_type is not None:
                filters.append(QuizQuestion.question_type == question_type)
            if keyword and keyword.strip():
                pattern = f"%{keyword.strip()}%"
                filters.append(QuizQuestion.question_text.ilike(pattern))

            total = int(
                (
                    await db.execute(
                        practice_pool(select(func.count(QuizQuestion.id))).where(*filters)
                    )
                ).scalar()
                or 0
            )
            rows = list(
                (
                    await db.execute(
                        practice_pool(select(QuizQuestion, QuizQuestionRevision))
                        .where(*filters)
                        .order_by(QuizQuestion.updated_at.desc(), QuizQuestion.id.desc())
                        .offset((page - 1) * page_size)
                        .limit(page_size)
                    )
                ).all()
            )
            items = []
            for question, revision in rows:
                items.append(
                    {
                        "id": int(question.id),
                        "library_id": int(question.library_id),
                        "module_id": (
                            int(question.module_id)
                            if question.module_id is not None
                            else None
                        ),
                        "knowledge_point_id": (
                            int(question.knowledge_point_id)
                            if question.knowledge_point_id is not None
                            else None
                        ),
                        "question_type": revision.question_type,
                        "question_text": revision.question_text,
                        "options": dict(sorted((revision.options or {}).items())),
                        "image_urls": sign_quiz_media_urls(
                            list(revision.image_urls or [])
                        ),
                        "option_image_urls": sign_quiz_media_map(
                            dict(getattr(revision, "option_image_urls", None) or {})
                        ),
                        "score": float(platform_question_score(question)),
                        "updated_at": question.updated_at,
                    }
                )
            return {"items": items, "total": total, "page": page, "page_size": page_size}

    async def load_selected_for_snapshot(self, db, question_ids: list[int]) -> list[tuple[QuizQuestion, QuizQuestionRevision]]:
        """按传入顺序加载并校验一组平台题，供发起测验时保存快照。"""
        if len(question_ids) != len(set(question_ids)):
            raise ValidationException("题目不能重复")
        rows = list(
            (
                await db.execute(
                    practice_pool(select(QuizQuestion, QuizQuestionRevision))
                    .join(QuizLibrary, QuizLibrary.id == QuizQuestion.library_id)
                    .where(
                        QuizQuestion.id.in_(question_ids),
                        *self._published_library_clause(),
                    )
                )
            ).all()
        )
        by_id = {int(question.id): (question, revision) for question, revision in rows}
        missing = [item for item in question_ids if item not in by_id]
        if missing:
            raise ValidationException("包含不可用、未发布或不属于已发布平台题库的题目")
        return [by_id[item] for item in question_ids]


__all__ = [
    "ClassroomPlatformBankService",
    "PLATFORM_QUESTION_TYPES",
    "platform_question_score",
    "platform_snapshot_fields",
    "signed_snapshot_images",
]
