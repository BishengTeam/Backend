"""Frozen admin request and response models for the new quiz API."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Literal

from pydantic import PrivateAttr, Field, JsonValue, field_validator, model_validator

from app.domain.community.src.rule.quiz import (
    QuizCategoryStatus,
    QuizImportSourceType,
    QuizImportStatus,
    QuizQuestionStatus,
    QuizQuestionType,
    QuizContentStatus,
    QuizLibraryAccessMode,
    QuizLibraryStatus,
    QUESTION_TYPE_IMPORT_ALIASES,
    normalize_category_name,
    normalize_question_payload,
    normalize_question_score,
    normalize_question_tags,
)
from app.schemas.quiz_contract import QuizAnswer, QuizContractModel


class AdminQuizCategoryQuery(QuizContractModel):
    status: QuizCategoryStatus | None = None
    parent_id: int | None = Field(default=None, ge=1)


class AdminQuizCategoryCreate(QuizContractModel):
    name: str = Field(min_length=1, max_length=128)
    parent_id: int | None = Field(default=None, ge=1)
    description: str | None = Field(default=None, max_length=256)
    sort_order: int = 0

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        return normalize_category_name(value)


class AdminQuizCategoryUpdate(QuizContractModel):
    lock_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    parent_id: int | None = Field(default=None, ge=1)
    description: str | None = Field(default=None, max_length=256)
    sort_order: int | None = None

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        return normalize_category_name(value) if value is not None else None

    @model_validator(mode="after")
    def require_change(self) -> "AdminQuizCategoryUpdate":
        if not (self.model_fields_set - {"lock_version"}):
            raise ValueError("at least one category field must be supplied")
        return self


class AdminQuizCategoryStatusUpdate(QuizContractModel):
    status: QuizCategoryStatus
    lock_version: int = Field(ge=1)


class AdminQuizCategoryResponse(QuizContractModel):
    id: int
    name: str
    normalized_name: str
    parent_id: int | None = None
    depth: int = Field(ge=1, le=3)
    description: str | None = None
    status: QuizCategoryStatus
    sort_order: int
    ever_had_question: bool
    lock_version: int = Field(ge=1)
    created_by: int
    updated_by: int
    created_at: datetime
    updated_at: datetime


class AdminQuizCategoryImpactQuery(QuizContractModel):
    action: Literal["disable", "move", "delete"]
    target_parent_id: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_action_parameters(self) -> "AdminQuizCategoryImpactQuery":
        if self.action != "move" and "target_parent_id" in self.model_fields_set:
            raise ValueError("target_parent_id is only valid for move")
        return self


class AdminQuizCategoryImpactResponse(QuizContractModel):
    category_id: int
    action: Literal["disable", "move", "delete"]
    target_parent_id: int | None = None
    descendant_category_count: int = Field(ge=0)
    draft_question_count: int = Field(ge=0)
    published_question_count: int = Field(ge=0)
    disabled_question_count: int = Field(ge=0)
    affected_new_pool_question_count: int = Field(ge=0)
    history_snapshot_affected: Literal[False] = False
    can_execute: bool
    blocking_reasons: list[str] = Field(default_factory=list)
    calculated_at: datetime


class AdminQuizQuestionQuery(QuizContractModel):
    import_default_ownership: bool | None = None
    unavailable_ownership: bool | None = None
    category_id: int | None = Field(default=None, ge=1)
    include_descendants: bool = False
    library_id: int | None = Field(default=None, ge=1)
    module_id: int | None = Field(default=None, ge=1)
    knowledge_point_id: int | None = Field(default=None, ge=1)
    question_id: int | None = Field(default=None, ge=1)
    question_type: QuizQuestionType | None = None
    status: QuizQuestionStatus | None = None
    keyword: str | None = Field(default=None, min_length=1, max_length=128)
    include_deleted: bool = False
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=2000)

    @model_validator(mode="after")
    def validate_hierarchy_filters(self) -> "AdminQuizQuestionQuery":
        v2_filters = [
            self.library_id,
            self.module_id,
            self.knowledge_point_id,
            self.question_id,
        ]
        if self.category_id is not None and any(value is not None for value in v2_filters):
            raise ValueError("legacy category_id cannot be combined with V2 hierarchy filters")
        return self


class AdminQuizQuestionCreate(QuizContractModel):
    category_id: int | None = Field(default=None, ge=1)
    knowledge_point_id: int | None = Field(default=None, ge=1)
    # quiz023：模块直挂——module_id 与 knowledge_point_id 二选一（与 category_id 互斥）。
    module_id: int | None = Field(default=None, ge=1)
    question_type: QuizQuestionType
    question_text: str = Field(min_length=1, max_length=1024)
    options: dict[str, str] | None = None
    correct_answer: QuizAnswer | None = None
    explanation: str | None = Field(default=None, max_length=1024)
    image_urls: list[str] = Field(default_factory=list, max_length=9)
    option_image_urls: dict[str, str] | None = None
    score: Decimal | None = None
    tags: list[str] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def normalize_draft(self) -> "AdminQuizQuestionCreate":
        if (
            sum(
                value is not None
                for value in (self.category_id, self.knowledge_point_id, self.module_id)
            )
            != 1
        ):
            raise ValueError(
                "exactly one of category_id, knowledge_point_id or module_id is required"
            )
        normalized = normalize_question_payload(
            question_type=self.question_type,
            question_text=self.question_text,
            options=self.options,
            correct_answer=self.correct_answer,
            explanation=self.explanation,
            image_urls=self.image_urls,
            option_image_urls=self.option_image_urls,
            require_publishable=False,
            score=self.score,
            tags=self.tags,
        )
        self.question_type = normalized.question_type
        self.question_text = normalized.question_text
        self.options = normalized.options
        self.correct_answer = normalized.correct_answer
        self.explanation = normalized.explanation
        self.image_urls = normalized.image_urls
        self.option_image_urls = normalized.option_image_urls
        self.score = normalized.score
        self.tags = normalized.tags
        return self


class AdminQuizQuestionUpdate(QuizContractModel):
    lock_version: int = Field(ge=1)
    category_id: int | None = Field(default=None, ge=1)
    knowledge_point_id: int | None = Field(default=None, ge=1)
    # quiz023：模块直挂——改归属时 module_id 与 knowledge_point_id 二选一。
    module_id: int | None = Field(default=None, ge=1)
    question_type: QuizQuestionType | None = None
    question_text: str | None = Field(default=None, min_length=1, max_length=1024)
    options: dict[str, str] | None = None
    correct_answer: QuizAnswer | None = None
    explanation: str | None = Field(default=None, max_length=1024)
    image_urls: list[str] | None = Field(default=None, max_length=9)
    option_image_urls: dict[str, str] | None = None
    score: Decimal | None = None
    tags: list[str] | None = Field(default=None, max_length=10)

    @model_validator(mode="after")
    def require_change(self) -> "AdminQuizQuestionUpdate":
        if not (self.model_fields_set - {"lock_version"}):
            raise ValueError("at least one question field must be supplied")
        if (
            sum(
                value is not None
                for value in (self.category_id, self.knowledge_point_id, self.module_id)
            )
            > 1
        ):
            raise ValueError(
                "category_id, knowledge_point_id and module_id are mutually exclusive"
            )
        return self


class AdminQuizQuestionResponse(QuizContractModel):
    import_default_ownership: bool = False
    id: int
    category_id: int | None = None
    library_id: int | None = None
    knowledge_point_id: int | None = None
    module_id: int | None = None
    question_type: QuizQuestionType
    status: QuizQuestionStatus
    question_text: str
    normalized_question_text: str
    options: dict[str, str] | None = None
    correct_answer: QuizAnswer | None = None
    explanation: str | None = None
    image_urls: list[str] = Field(default_factory=list)
    option_image_urls: dict[str, str] = Field(default_factory=dict)
    score: Decimal | None = None
    tags: list[str] = Field(default_factory=list)
    ever_published: bool
    published_at: datetime | None = None
    disabled_at: datetime | None = None
    deleted_at: datetime | None = None
    restore_until: datetime | None = None
    current_revision_id: int | None = None
    current_revision_no: int | None = None
    pending_revision_id: int | None = None
    pending_revision_no: int | None = None
    has_pending_revision: bool = False
    lock_version: int = Field(ge=1)
    created_by: int
    updated_by: int
    created_at: datetime
    updated_at: datetime


class AdminQuizQuestionRevisionResponse(QuizContractModel):
    id: int
    question_id: int
    revision_no: int = Field(ge=1)
    status: Literal["draft", "published", "superseded", "discarded"]
    question_type: QuizQuestionType
    question_text: str
    normalized_question_text: str
    options: dict[str, str] | None = None
    correct_answer: QuizAnswer | None = None
    explanation: str | None = None
    image_urls: list[str] = Field(default_factory=list)
    option_image_urls: dict[str, str] = Field(default_factory=dict)
    published_at: datetime | None = None
    created_by: int | None = None
    created_at: datetime


class AdminQuizVersionRequest(QuizContractModel):
    lock_version: int = Field(ge=1)


class AdminQuizBatchTarget(QuizContractModel):
    revision_id: int | None = Field(default=None, ge=1)
    question_id: int = Field(ge=1)
    lock_version: int = Field(ge=1)


class AdminQuizBatchRequest(QuizContractModel):
    items: list[AdminQuizBatchTarget] = Field(min_length=1, max_length=100)

    @field_validator("items")
    @classmethod
    def reject_duplicates(
        cls, value: list[AdminQuizBatchTarget]
    ) -> list[AdminQuizBatchTarget]:
        ids = [item.question_id for item in value]
        if len(ids) != len(set(ids)):
            raise ValueError("question_id cannot be repeated")
        return value


class AdminQuizBatchItemError(QuizContractModel):
    question_id: int
    code: int
    field: str | None = None
    message: str


class AdminQuizScopeDeleteRequest(QuizContractModel):
    """按范围一键清空题目：必须且只能指定一个范围。"""

    library_id: int | None = Field(default=None, ge=1)
    module_id: int | None = Field(default=None, ge=1)
    knowledge_point_id: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def require_single_scope(self) -> "AdminQuizScopeDeleteRequest":
        if sum(bool(v) for v in (self.library_id, self.module_id, self.knowledge_point_id)) != 1:
            raise ValueError("必须且只能指定 library_id / module_id / knowledge_point_id 之一")
        return self


class AdminQuizBatchResponse(QuizContractModel):
    succeeded: bool
    updated_count: int = Field(ge=0)
    errors: list[AdminQuizBatchItemError] = Field(default_factory=list)


class AdminQuizQuestionStatsResponse(QuizContractModel):
    question_id: int
    practice_first_attempts: int = Field(ge=0)
    practice_first_correct: int = Field(ge=0)
    practice_first_accuracy: Decimal = Field(ge=0, le=100)
    exam_answers: int = Field(ge=0)
    exam_correct: int = Field(ge=0)
    exam_accuracy: Decimal = Field(ge=0, le=100)
    aggregated_through: datetime | None = None


class AdminQuizStatsOverviewResponse(QuizContractModel):
    calculated_at: datetime
    aggregated_through: datetime | None = None
    library_count: int = Field(ge=0)
    draft_library_count: int = Field(ge=0)
    published_library_count: int = Field(ge=0)
    suspended_library_count: int = Field(ge=0)
    archived_library_count: int = Field(ge=0)
    module_count: int = Field(ge=0)
    active_module_count: int = Field(ge=0)
    disabled_module_count: int = Field(ge=0)
    knowledge_point_count: int = Field(ge=0)
    active_knowledge_point_count: int = Field(ge=0)
    disabled_knowledge_point_count: int = Field(ge=0)
    question_count: int = Field(ge=0)
    draft_question_count: int = Field(ge=0)
    published_question_count: int = Field(ge=0)
    disabled_question_count: int = Field(ge=0)
    practice_session_count: int = Field(ge=0)
    practice_first_attempts: int = Field(ge=0)
    practice_first_correct: int = Field(ge=0)
    practice_first_accuracy: Decimal = Field(ge=0, le=100)
    completed_exam_count: int = Field(ge=0)
    timed_out_exam_count: int = Field(ge=0)
    exam_answers: int = Field(ge=0)
    exam_correct: int = Field(ge=0)
    exam_accuracy: Decimal = Field(ge=0, le=100)


class AdminQuizStatsQuestionQuery(QuizContractModel):
    library_id: int | None = Field(default=None, ge=1)
    module_id: int | None = Field(default=None, ge=1)
    knowledge_point_id: int | None = Field(default=None, ge=1)
    question_type: QuizQuestionType | None = None
    status: QuizQuestionStatus | None = None
    include_deleted: bool = False
    keyword: str | None = Field(default=None, min_length=1, max_length=128)
    sort: Literal["updated_at", "practice_first_attempts", "practice_wrong_count"] = (
        "updated_at"
    )
    order: Literal["asc", "desc"] = "desc"
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=2000)


class AdminQuizQuestionStatsListItem(QuizContractModel):
    question_id: int
    question_text: str
    library_id: int
    library_name: str
    module_id: int
    module_name: str
    # quiz023：模块直挂题无知识点。
    knowledge_point_id: int | None = None
    knowledge_point_name: str | None = None
    question_type: QuizQuestionType
    status: QuizQuestionStatus
    practice_first_attempts: int = Field(ge=0)
    practice_first_correct: int = Field(ge=0)
    practice_first_accuracy: Decimal = Field(ge=0, le=100)
    exam_answers: int = Field(ge=0)
    exam_correct: int = Field(ge=0)
    exam_accuracy: Decimal = Field(ge=0, le=100)
    aggregated_through: datetime | None = None


class AdminQuizDailyStatsQuery(QuizContractModel):
    days: Literal[7, 30, 90] = 30


class AdminQuizDailyStatsItem(QuizContractModel):
    date: date
    practice_attempts: int = Field(ge=0)
    active_users: int = Field(ge=0)


class AdminQuizUserStatsQuery(QuizContractModel):
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=2000)


class AdminQuizUserStatsListItem(QuizContractModel):
    user_id: int
    nickname: str | None = None
    # 姓名：自填姓名优先，其次已审核通过的实名姓名（与「学生数据」口径一致）
    name: str | None = None
    name_source: Literal["declared", "realname", "none"] = "none"
    phone: str | None = None
    practice_total_attempts: int = Field(ge=0)
    practice_first_attempts: int = Field(ge=0)
    practice_first_correct: int = Field(ge=0)
    practice_answered_questions: int = Field(ge=0)
    checkin_days: int = Field(ge=0)
    consecutive_days: int = Field(ge=0)


class AdminQuizUserPracticeQuery(QuizContractModel):
    user_id: int = Field(ge=1)
    library_id: int = Field(ge=1)
    date_from: date
    date_to: date

    @model_validator(mode="after")
    def validate_range(self) -> "AdminQuizUserPracticeQuery":
        if self.date_from > self.date_to:
            raise ValueError("date_from cannot be after date_to")
        if (self.date_to - self.date_from).days > 366:
            raise ValueError("practice query range cannot exceed 366 days")
        return self


class AdminQuizUserPracticeDay(QuizContractModel):
    date: date
    attempts: int = Field(ge=0)
    correct: int = Field(ge=0)
    accuracy: Decimal = Field(ge=0, le=100)


class AdminQuizUserExamRound(QuizContractModel):
    exam_id: int
    status: Literal["in_progress", "completed", "timed_out", "abandoned"]
    started_at: datetime
    settled_at: datetime | None = None
    question_count: int = Field(ge=10, le=100)
    correct_count: int | None = Field(default=None, ge=0)
    wrong_count: int | None = Field(default=None, ge=0)
    unanswered_count: int | None = Field(default=None, ge=0)
    score: Decimal | None = Field(default=None, ge=0, le=100)


class AdminQuizUserPracticeStats(QuizContractModel):
    user_id: int
    library_id: int
    date_from: date
    date_to: date
    total_attempts: int = Field(ge=0)
    answered_questions: int = Field(ge=0)
    first_attempts: int = Field(ge=0)
    first_correct: int = Field(ge=0)
    first_accuracy: Decimal = Field(ge=0, le=100)
    active_days: int = Field(ge=0)
    daily: list[AdminQuizUserPracticeDay]
    exam_rounds: list[AdminQuizUserExamRound]
    exam_settled_count: int = Field(ge=0)
    exam_average_score: Decimal | None = Field(default=None, ge=0, le=100)
    exam_highest_score: Decimal | None = Field(default=None, ge=0, le=100)
    exam_latest_score: Decimal | None = Field(default=None, ge=0, le=100)


class AdminQuizStudentStatsQuery(QuizContractModel):
    """按题库汇总学生练习 + 考试情况（管理后台「学生数据」）。

    library_id 必填：练习统计需按题库 join 题目过滤；不提供全库混算。
    date_from/date_to 必须同时提供或同时省略。
    note/note_is_null 为可选批次筛选（激活码备注，精确匹配：「选批次＝该批已兑换名册」）。
    """

    library_id: int = Field(ge=1)
    date_from: date | None = None
    date_to: date | None = None
    note: str | None = Field(default=None, max_length=512)
    note_is_null: bool = False
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=2000)

    @model_validator(mode="after")
    def validate_range(self) -> "AdminQuizStudentStatsQuery":
        if self.note is not None and self.note_is_null:
            raise ValueError("note and note_is_null are mutually exclusive")
        if (self.date_from is None) != (self.date_to is None):
            raise ValueError("date_from and date_to must be provided together")
        if self.date_from is not None and self.date_to is not None:
            if self.date_from > self.date_to:
                raise ValueError("date_from cannot be after date_to")
            if (self.date_to - self.date_from).days > 366:
                raise ValueError("student stats range cannot exceed 366 days")
        return self


class AdminQuizStudentStatsItem(QuizContractModel):
    """一行 = 一个学生；练习口径含重做，考试口径仅已结算且已出分。"""

    user_id: int
    # 姓名优先级：自填 declared_name > 实名 real_name > 未填写
    name: str | None = None
    name_source: Literal["declared", "realname", "none"] = "none"
    phone: str | None = None
    # 练习
    practice_total_attempts: int = Field(ge=0)
    practice_first_attempts: int = Field(ge=0)
    practice_first_correct: int = Field(ge=0)
    practice_first_accuracy: Decimal = Field(ge=0, le=100)
    practice_answered_questions: int = Field(ge=0)
    practice_active_days: int = Field(ge=0)
    practice_last_at: datetime | None = None
    # 考试（已交卷/超时结算且已出分）
    exam_count: int = Field(ge=0)
    exam_average_score: Decimal | None = Field(default=None, ge=0, le=100)
    exam_high_score: Decimal | None = Field(default=None, ge=0, le=100)
    exam_low_score: Decimal | None = Field(default=None, ge=0, le=100)
    exam_pass_count: int = Field(ge=0)
    exam_pass_rate: Decimal | None = Field(default=None, ge=0, le=100)
    exam_last_at: datetime | None = None
    # 批次筛选（选备注时）才有值：该生在本批使用的是哪个码、何时兑换。
    # 未选批次时为 None；姓名/手机号在生产上多为空，码是核对名册的唯一标识。
    activation_code: str | None = None
    redeemed_at: datetime | None = None


class AdminQuizImageUploadCreate(QuizContractModel):
    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(min_length=1, max_length=128)
    size_bytes: int = Field(gt=0, le=10 * 1024 * 1024)


class AdminQuizImageUploadResponse(QuizContractModel):
    object_key: str
    upload_url: str
    public_url: str
    content_type: str
    expires_at: datetime


class AdminQuizCsvImportMetadata(QuizContractModel):
    filename: str = Field(min_length=1, max_length=255)
    size_bytes: int = Field(ge=1, le=10 * 1024 * 1024)


class AdminQuizImportQuestion(QuizContractModel):
    _default_module: bool = PrivateAttr(default=False)
    _default_point: bool = PrivateAttr(default=False)
    category_path: list[str] = Field(default_factory=list, max_length=3)
    module_name: str | None = Field(default=None, max_length=128)
    knowledge_point_name: str | None = Field(default=None, max_length=128)
    question_type: QuizQuestionType
    question_text: str = Field(min_length=1, max_length=1024)
    options: dict[str, str] | None = None
    correct_answer: QuizAnswer | None = None
    explanation: str | None = Field(default=None, max_length=1024)
    image_urls: object = Field(default_factory=list)
    option_image_urls: object = None
    score: Decimal | None = None
    tags: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("question_type", mode="before")
    @classmethod
    def normalize_type_alias(cls, value: object) -> object:
        if isinstance(value, str):
            return QUESTION_TYPE_IMPORT_ALIASES.get(value.strip(), value.strip())
        return value

    @field_validator("score", mode="before")
    @classmethod
    def normalize_score(cls, value: object) -> object:
        return normalize_question_score(value)

    @field_validator("tags", mode="before")
    @classmethod
    def normalize_tags(cls, value: object) -> object:
        return normalize_question_tags(value)

    @field_validator("category_path")
    @classmethod
    def normalize_path(cls, value: list[str]) -> list[str]:
        return [normalize_category_name(part) if part.strip() else "" for part in value]

    @model_validator(mode="before")
    @classmethod
    def normalize_ownership(cls, value):
        if isinstance(value, dict):
            value = dict(value)
            explicit = [str(value.get(key) or "").strip() for key in ("module_name", "knowledge_point_name")]
            if any(explicit):
                legacy = value.get("category_path") or []
                canonical = [normalize_category_name(str(part)) if str(part).strip() else "" for part in legacy] if isinstance(legacy, list) else legacy
                if legacy and (not isinstance(canonical, list) or canonical + [""] * max(0, 2 - len(canonical)) != [normalize_category_name(p) if p else "" for p in explicit]):
                    raise ValueError("模块、知识点与旧分类路径不一致，请只填写一套一致的归属")
                value["category_path"] = explicit
        return value

    @model_validator(mode="after")
    def normalize_question(self) -> "AdminQuizImportQuestion":
        normalized = normalize_question_payload(
            question_type=self.question_type,
            question_text=self.question_text,
            options=self.options,
            correct_answer=self.correct_answer,
            explanation=self.explanation,
            image_urls=self.image_urls,
            option_image_urls=self.option_image_urls,
            require_publishable=False,
            score=self.score,
            tags=self.tags,
        )
        self.question_type = normalized.question_type
        self.question_text = normalized.question_text
        self.options = normalized.options
        self.correct_answer = normalized.correct_answer
        self.explanation = normalized.explanation
        self.image_urls = normalized.image_urls
        self.option_image_urls = normalized.option_image_urls
        self.score = normalized.score
        self.tags = normalized.tags
        return self


class AdminQuizJsonImportRequest(QuizContractModel):
    library_id: int | None = Field(default=None, ge=1)
    questions: list[AdminQuizImportQuestion] = Field(min_length=1, max_length=5000)


class AdminQuizImportJobQuery(QuizContractModel):
    library_id: int | None = Field(default=None, ge=1)
    status: QuizImportStatus | None = None
    source_type: QuizImportSourceType | None = None
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=2000)


class AdminQuizImportJobResponse(QuizContractModel):
    source_filename: str | None = None
    id: int
    admin_id: int | None = None
    library_id: int | None = None
    source_type: QuizImportSourceType
    status: QuizImportStatus
    source_size_bytes: int = Field(ge=1, le=10 * 1024 * 1024)
    total_rows: int = Field(ge=0, le=5000)
    validated_rows: int = Field(ge=0, le=5000)
    created_count: int = Field(ge=0, le=5000)
    error_count: int = Field(ge=0)
    heartbeat_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    retry_count: int = Field(ge=0)
    error_message: str | None = None
    report_available: bool
    lock_version: int = Field(ge=1)
    validation_version: int = Field(ge=0)
    impact_version: str | None = Field(default=None, min_length=64, max_length=64)
    missing_category_count: int = Field(ge=0, le=500)
    affected_question_count: int = Field(ge=0, le=5000)
    confirmed_by: int | None = None
    confirmed_at: datetime | None = None
    execution_protected_until: datetime | None = None
    expires_at: datetime
    created_at: datetime
    updated_at: datetime


class AdminQuizSignedUrlResponse(QuizContractModel):
    url: str
    expires_at: datetime


class AdminQuizImportReportError(QuizContractModel):
    """One row-level validation error in an import report."""

    row: int | None = Field(default=None, ge=1)
    question_index: int | None = Field(default=None, ge=1)
    field: str | None = Field(default=None, min_length=1, max_length=128)
    error_code: str | None = Field(default=None, min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=1024)


class AdminQuizImportReportResponse(QuizContractModel):
    job_id: int = Field(ge=1)
    errors: list[AdminQuizImportReportError]


class AdminQuizImportErrorQuery(QuizContractModel):
    field: str | None = Field(default=None, min_length=1, max_length=128)
    page: int = Field(default=1, ge=1)


class AdminQuizImportErrorPage(QuizContractModel):
    items: list[AdminQuizImportReportError]
    total: int = Field(ge=0)
    page: int = Field(ge=1)
    page_size: Literal[50] = 50
    available_fields: list[str] = Field(default_factory=list)
    validation_version: int = Field(ge=0)


class AdminQuizImportCategoryImpactNode(QuizContractModel):
    is_import_default: bool = False
    entity_status: str | None = None
    entity_version: int | None = None
    name: str = Field(min_length=1, max_length=128)
    path: list[str] = Field(min_length=1, max_length=3)
    depth: int = Field(ge=1, le=3)
    status: Literal["existing", "will_create", "blocked"]
    category_id: int | None = None
    direct_question_count: int = Field(ge=0, le=5000)
    subtree_question_count: int = Field(ge=0, le=5000)
    blocking_reasons: list[str] = Field(default_factory=list)
    children: list["AdminQuizImportCategoryImpactNode"] = Field(default_factory=list)


class AdminQuizImportCategoryImpactResponse(QuizContractModel):
    job_id: int = Field(ge=1)
    status: QuizImportStatus
    tree: list[AdminQuizImportCategoryImpactNode]
    new_category_count: int = Field(ge=0, le=500)
    reused_category_count: int = Field(ge=0)
    affected_question_count: int = Field(ge=0, le=5000)
    blocking_reasons: list[str] = Field(default_factory=list)
    lock_version: int = Field(ge=1)
    impact_version: str = Field(min_length=64, max_length=64)
    calculated_at: datetime


class AdminQuizImportConfirmCategoriesRequest(QuizContractModel):
    lock_version: int = Field(ge=1)
    impact_version: str = Field(pattern=r"^[0-9a-f]{64}$")


class AdminQuizImportCancelRequest(QuizContractModel):
    lock_version: int = Field(ge=1)


class AdminQuizAuditQuery(QuizContractModel):
    admin_id: int | None = Field(default=None, ge=1)
    action: str | None = Field(default=None, min_length=1, max_length=64)
    object_type: str | None = Field(default=None, min_length=1, max_length=64)
    object_id: int | None = Field(default=None, ge=1)
    result: Literal["succeeded", "failed"] | None = None
    request_id: str | None = Field(default=None, min_length=1, max_length=64)
    start_at: datetime | None = None
    end_at: datetime | None = None
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=2000)

    @field_validator("start_at", "end_at")
    @classmethod
    def require_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("audit time filters must include timezone")
        return value

    @model_validator(mode="after")
    def validate_time_range(self) -> "AdminQuizAuditQuery":
        if self.start_at is not None and self.end_at is not None:
            if self.start_at.astimezone(timezone.utc) > self.end_at.astimezone(timezone.utc):
                raise ValueError("start_at must be earlier than or equal to end_at")
        return self


class AdminQuizAuditFieldChange(QuizContractModel):
    before: JsonValue | None = None
    after: JsonValue | None = None


class AdminQuizAuditLogResponse(QuizContractModel):
    id: int
    actor_type: Literal["admin", "system"]
    admin_id: int | None = None
    admin_name: str | None = None
    permission: str | None = None
    request_id: str | None = None
    ip_address: str | None = None
    action: str
    object_type: str
    object_id: int | None = None
    result: Literal["succeeded", "failed"]
    changed_fields: dict[str, AdminQuizAuditFieldChange] | None = None
    target_ids: list[int] | None = None
    error_summary: str | None = None
    created_at: datetime

    @field_validator("changed_fields", mode="before")
    @classmethod
    def normalize_legacy_changed_fields(
        cls,
        value: dict[str, JsonValue] | None,
    ) -> dict[str, AdminQuizAuditFieldChange] | None:
        """Adapt pre-contract audit rows whose field value was a scalar."""
        if value is None:
            return None
        normalized: dict[str, AdminQuizAuditFieldChange] = {}
        for field, change in value.items():
            if isinstance(change, dict) and ("before" in change or "after" in change):
                normalized[field] = AdminQuizAuditFieldChange(**change)
            else:
                normalized[field] = AdminQuizAuditFieldChange(before=None, after=change)
        return normalized


# ── Fixed hierarchy V2 ──


class AdminQuizLibraryQuery(QuizContractModel):
    view: Literal["working", "archived", "trash"] | None = None
    status: QuizLibraryStatus | None = None
    access_mode: QuizLibraryAccessMode | None = None
    keyword: str | None = Field(default=None, min_length=1, max_length=128)
    include_deleted: bool = False


class AdminQuizLibraryCreate(QuizContractModel):
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    cover_url: str | None = Field(default=None, max_length=512)
    details: str | None = Field(default=None, max_length=10000)
    access_mode: QuizLibraryAccessMode = QuizLibraryAccessMode.PENDING
    price_cents: int = Field(default=0, ge=0, le=2147483647)
    vendor_tag: Literal["h3c", "nisp", "sangfor", "none"] = "none"
    sort_order: int = 0

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        return normalize_category_name(value)


class AdminQuizLibraryUpdate(QuizContractModel):
    lock_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    cover_url: str | None = Field(default=None, max_length=512)
    details: str | None = Field(default=None, max_length=10000)
    access_mode: QuizLibraryAccessMode | None = None
    price_cents: int = Field(default=0, ge=0, le=2147483647)
    vendor_tag: Literal["h3c", "nisp", "sangfor", "none"] | None = None
    v2_enabled: bool | None = None
    sort_order: int | None = None

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        return normalize_category_name(value) if value is not None else None

    @model_validator(mode="after")
    def require_change(self) -> "AdminQuizLibraryUpdate":
        if not (self.model_fields_set - {"lock_version"}):
            raise ValueError("at least one library field must be supplied")
        return self


class AdminQuizLibraryStatusUpdate(QuizContractModel):
    action: Literal[
        "publish",
        "suspend",
        "restore",
        "archive",
        "delete",
        "undo_delete",
        "reconcile_migration",
    ]
    lock_version: int = Field(ge=1)


class AdminQuizLibraryAccessModeConvert(QuizContractModel):
    lock_version: int = Field(ge=1)
    target_mode: QuizLibraryAccessMode
    price_cents: int | None = Field(default=None, ge=0, le=2147483647)


class AdminQuizLibraryAccessModeConvertResponse(QuizContractModel):
    library: AdminQuizLibraryResponse
    sessions_affected: int = Field(ge=0)


class AdminQuizCourseBindingCreate(QuizContractModel):
    course_id: int = Field(ge=1)


class AdminQuizCourseOptionResponse(QuizContractModel):
    """Narrow course projection available to quiz administrators."""

    id: int
    title: str
    status: Literal["draft", "published", "offline", "archived"]


class AdminQuizCourseBindingStatusUpdate(QuizContractModel):
    status: Literal["active", "inactive"]
    lock_version: int = Field(ge=1)


class AdminQuizCourseBindingResponse(QuizContractModel):
    id: int
    course_id: int
    library_id: int
    status: Literal["active", "inactive"]
    lock_version: int = Field(ge=1)
    created_by: int | None = None
    updated_by: int | None = None
    created_at: datetime
    updated_at: datetime


class AdminQuizLibraryResponse(QuizContractModel):
    id: int
    library_code: str
    name: str
    normalized_name: str
    description: str | None = None
    cover_url: str | None = None
    details: str | None = None
    access_mode: QuizLibraryAccessMode
    vendor_tag: Literal["h3c", "nisp", "sangfor", "none"]
    price_cents: int = Field(default=0, ge=0)
    system_kind: Literal["none", "migration_quarantine"]
    migration_state: Literal["pending_review", "needs_organization", "ready"]
    status: QuizLibraryStatus
    v2_enabled: bool
    sort_order: int
    lock_version: int = Field(ge=1)
    published_at: datetime | None = None
    suspended_at: datetime | None = None
    archived_at: datetime | None = None
    deleted_at: datetime | None = None
    restore_until: datetime | None = None
    open_migration_issue_count: int = Field(default=0, ge=0)
    module_count: int = Field(default=0, ge=0)
    knowledge_point_count: int = Field(default=0, ge=0)
    question_count: int = Field(default=0, ge=0)
    created_at: datetime
    updated_at: datetime


class AdminQuizPracticeCounts(QuizContractModel):
    practicable: int
    unpublished: int
    disabled: int
    unavailable_ownership: int
    invalid_revision: int


class AdminQuizLibraryListItem(AdminQuizLibraryResponse):
    practice_counts: AdminQuizPracticeCounts | None = None


class AdminQuizModuleCreate(QuizContractModel):
    library_id: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=256)
    sort_order: int = 0

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        return normalize_category_name(value)


class AdminQuizModuleUpdate(QuizContractModel):
    lock_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=256)
    sort_order: int | None = None

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        return normalize_category_name(value) if value is not None else None

    @model_validator(mode="after")
    def require_change(self) -> "AdminQuizModuleUpdate":
        if not (self.model_fields_set - {"lock_version"}):
            raise ValueError("at least one module field must be supplied")
        return self


class AdminQuizKnowledgePointCreate(QuizContractModel):
    module_id: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=256)
    sort_order: int = 0

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        return normalize_category_name(value)


class AdminQuizKnowledgePointUpdate(QuizContractModel):
    lock_version: int = Field(ge=1)
    module_id: int | None = Field(default=None, ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=256)
    sort_order: int | None = None

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        return normalize_category_name(value) if value is not None else None

    @model_validator(mode="after")
    def require_change(self) -> "AdminQuizKnowledgePointUpdate":
        if not (self.model_fields_set - {"lock_version"}):
            raise ValueError("at least one knowledge point field must be supplied")
        return self


class AdminQuizContentStatusUpdate(QuizContractModel):
    status: Literal[QuizContentStatus.ACTIVE, QuizContentStatus.DISABLED]
    lock_version: int = Field(ge=1)


class AdminQuizKnowledgePointResponse(QuizContractModel):
    is_import_default: bool = False
    id: int
    library_id: int
    module_id: int
    name: str
    normalized_name: str
    description: str | None = None
    status: QuizContentStatus
    system_kind: Literal["none", "uncategorized"]
    sort_order: int
    lock_version: int = Field(ge=1)
    question_count: int = Field(default=0, ge=0)
    disabled_at: datetime | None = None
    deleted_at: datetime | None = None
    restore_until: datetime | None = None
    created_at: datetime
    updated_at: datetime


class AdminQuizModuleResponse(QuizContractModel):
    is_import_default: bool = False
    id: int
    library_id: int
    name: str
    normalized_name: str
    description: str | None = None
    status: QuizContentStatus
    system_kind: Literal["none", "pending_organization"]
    sort_order: int
    lock_version: int = Field(ge=1)
    question_count: int = Field(default=0, ge=0)
    # quiz023：模块直挂题（无知识点）数量。
    direct_question_count: int = Field(default=0, ge=0)
    knowledge_points: list[AdminQuizKnowledgePointResponse] = Field(default_factory=list)
    disabled_at: datetime | None = None
    deleted_at: datetime | None = None
    restore_until: datetime | None = None
    created_at: datetime
    updated_at: datetime


class AdminQuizContentTreeResponse(QuizContractModel):
    library_id: int
    modules: list[AdminQuizModuleResponse]


class AdminQuizMigrationIssueResponse(QuizContractModel):
    id: int
    library_id: int
    severity: Literal["warning", "blocking"]
    status: Literal["open", "resolved"]
    issue_code: str
    legacy_object_type: Literal["category", "question"]
    legacy_id: int
    original_path: list[dict[str, JsonValue]]
    resolution: str
    resolved_at: datetime | None = None
    created_at: datetime


class AdminQuizMigrationReportResponse(QuizContractModel):
    generated_at: datetime
    library_count: int = Field(ge=0)
    ready_library_count: int = Field(ge=0)
    pending_library_count: int = Field(ge=0)
    open_blocking_issue_count: int = Field(ge=0)
    mapped_category_count: int = Field(ge=0)
    mapped_question_count: int = Field(ge=0)
    issues: list[AdminQuizMigrationIssueResponse]


AdminQuizActivationDisplayStatus = Literal["issued", "redeemed", "revoked", "expired"]


class AdminQuizActivationCodeCreate(QuizContractModel):
    """批量生成题库激活码（quiz018）；quiz022 起效期自兑换时起算，支持自定义码内容。"""

    quantity: int = Field(default=1, ge=1, le=500)
    note: str | None = Field(default=None, max_length=512)

    validity_days: Literal[1, 3, 7, 30, 60, 90, 365] | None = None
    custom_code: str | None = Field(default=None, max_length=64)

    @field_validator("validity_days", mode="before")
    @classmethod
    def validate_validity_days(cls, value):
        if value is not None and type(value) is not int:
            raise ValueError("激活后有效期必须使用指定的天数档位")
        return value


class AdminQuizActivationCodeQuery(QuizContractModel):
    library_id: int = Field(ge=1)
    status: AdminQuizActivationDisplayStatus | None = None
    # 批次（= 激活码备注，同一批生成共用一句备注）：精确匹配。
    # note_is_null=True 表示筛选历史上没写备注的码；与 note 互斥。
    note: str | None = Field(default=None, max_length=512)
    note_is_null: bool = False
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=2000)

    @model_validator(mode="after")
    def validate_note_filter(self) -> "AdminQuizActivationCodeQuery":
        if self.note is not None and self.note_is_null:
            raise ValueError("note and note_is_null are mutually exclusive")
        return self


class AdminQuizActivationCodeItem(QuizContractModel):
    id: int
    code: str  # 随机码展示格式 XXXX-XXXX-XXXX-XXXX；自定义码原样展示
    status: AdminQuizActivationDisplayStatus
    note: str | None = None
    redeemed_by: int | None = None
    redeemed_by_phone: str | None = None
    redeemed_at: datetime | None = None
    created_at: datetime
    # quiz022：expires_at 仅为 code_schema=2 旧版兼容占位（恒 None），
    # validity_days 为 code_schema=3 新形状字段（NULL = 激活后永久）。
    expires_at: datetime | None = None
    validity_days: int | None = None


class AdminQuizActivationCodeGenerateResponse(QuizContractModel):
    codes: list[str] = Field(min_length=1)
    expires_at: datetime | None = None
    validity_days: int | None = None


class AdminQuizActivationCodeBatchItem(QuizContractModel):
    """一个「批次」= 同库同一句激活码备注下的全部码（备注为空单独成组）。"""

    note: str | None = None
    code_count: int = Field(ge=0)
    redeemed_count: int = Field(ge=0)
    revoked_count: int = Field(ge=0)
    last_created_at: datetime


class AdminQuizOwnershipMoveRequest(AdminQuizBatchRequest):
    library_id: int = Field(ge=1)
    # quiz023：下沉/移动支持仅模块目标，与知识点目标二选一。
    knowledge_point_id: int | None = Field(default=None, ge=1)
    module_id: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_target(self) -> "AdminQuizOwnershipMoveRequest":
        if (
            self.knowledge_point_id is None
        ) == (
            self.module_id is None
        ):
            raise ValueError("exactly one of knowledge_point_id or module_id is required")
        return self


class AdminQuizKnowledgePointDelete(QuizContractModel):
    """删除知识点（quiz023）：题目可下沉为模块直挂后再删。"""

    lock_version: int = Field(ge=1)
    move_questions_to_module: bool = False


class AdminQuizPublicationRequest(QuizContractModel):
    preflight_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_key: str = Field(min_length=16, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    lock_version: int = Field(ge=1)
    items: list[AdminQuizBatchTarget] = Field(default_factory=list, max_length=5000)
    publish_library: bool = False
    open_entry: bool = False

    @model_validator(mode="after")
    def validate_selection(self):
        ids = [i.question_id for i in self.items]
        if len(ids) != len(set(ids)) or any(i.revision_id is None for i in self.items):
            raise ValueError("请选择不重复的题目及其明确修订版本")
        if not self.items and not self.publish_library and not self.open_entry:
            raise ValueError("请至少选择一项发布操作")
        return self


class AdminQuizPublicationResumeRequest(QuizContractModel):
    preflight_version: str = Field(pattern=r"^[0-9a-f]{64}$")
