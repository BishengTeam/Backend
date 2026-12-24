from __future__ import annotations
from app.services.registration_payment_guard import payment_summary, require_review_payment
"""H3C exam-batch registration, review, and material-resubmission workflow."""


import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from pydantic import ValidationError as PydanticValidationError

from sqlalchemy import func, or_, select, update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapter.database import get_db_ctx
from app.models.cert_product import CertProduct
from app.domain.h3c.src.index import (
    H3C_REGISTRATION_TYPES,
    H3cExamBatch,
    H3cMaterial,
    H3cMaterialUpload,
    H3cRefundRequest,
    H3cRegistration,
    H3cReview,
    H3cRegistrationVersion,
    H3cCorrectionRequest,
    H3cExportItem,
    H3cExportJob,
)
from app.domain.order.src.index import (
    INVENTORY_LOCK_ACTION,
    Order,
    add_inventory_record,
    apply_order_status_transition,
    confirm_inventory_sale,
    lock_inventory,
    release_inventory_lock,
)
from app.domain.plan.src.index import Plan
from app.domain.user.src.index import User, UserRealname
from app.integrations.wechat import WechatClient
from app.port.config import settings
from app.integrations.h3c_storage import H3cObjectStorage, assert_owned_source_key
from app.port.exceptions import BusinessException, ConflictException, NotFoundException, ValidationException
from app.schemas.common import PaginatedData
from app.schemas.h3c_registration import (
    H3cMaterialResponse,
    H3cMaterialUploadResponse,
    H3cOrderCreate,
    H3cProfileDefaults,
    H3cRegistrationRefundSummary,
    H3cRegistrationResponse,
    H3cResubmissionCreate,
    H3cReviewDecision,
    H3cReviewResponse,
    H3cRejectRefundRequest,
    H3cUserExamBatchResponse,
    H3cCorrectionRequestResponse,
    H3cRegistrationVersionResponse,
    H3cStudentQualification,
)
from app.services.agreement_template import ensure_accepted
from app.services.consultation_group import ConsultationGroupService
from app.services.certification_identity import (
    assert_submitted_identity,
    lock_verified_identity,
    verified_identity_snapshot,
)
from app.services.plan_enrollment import PlanEnrollmentService
from app.services.user import UserService
from app.utils.payment import generate_out_trade_no


H3C_ACTIVE_STATUSES = (
    "pending_payment",
    "pending_review",
    "rejected_awaiting_resubmission",
    "pending_refund_confirmation",
    "refund_processing",
    "approved",
    "final_approved",
)

# H3C batch cards remain visible after enrollment closes or the exam finishes.
# Drafts, cancelled batches, and archived batches are not public catalog content.
H3C_VISIBLE_PLAN_STATUSES = (
    "published",
    "registration_closed",
    "finalized",
)
H3C_CORRECTABLE_FIELDS = {"phone", "email", "school", "address", "verify_code", "student_verification_method"}


def student_correction_scope(registration_type, fields, materials):
    fields, materials = set(fields or []), set(materials or [])
    if registration_type == "student" and (
        fields & {"verify_code", "student_verification_method"} or "student_proof" in materials
    ):
        fields.update({"verify_code", "student_verification_method"})
        materials.add("student_proof")
    return fields, materials


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _birth_date_from_idcard(value: str) -> str:
    return f"{value[6:10]}/{value[10:12]}/{value[12:14]}"




def _extract_identity_tag(product) -> str:
    """从产品代码推导身份标签（v2 产品级，不再读批次级）。"""
    code = getattr(product, 'code', '') or ''
    return code.split('-')[0] if '-' in code else code

def _price(batch: H3cExamBatch, registration_type: str) -> int:
    """v2 已废弃：单产品路径在 create_order 内直接从产品级读取。
    此函数仅作为类型存根保留，不再应被调用。"""
    raise NotImplementedError("Use product-level pricing in create_order")


class H3cRegistrationService:
    def __init__(self, storage: H3cObjectStorage | None = None) -> None:
        self.storage = storage or H3cObjectStorage()

    async def get_profile_defaults(self, user_id: int) -> H3cProfileDefaults:
        profile = await UserService().get_profile(user_id)
        return H3cProfileDefaults(
            identity_status=profile.identity_status,
            candidate_name=profile.real_name,
            gender=profile.gender,
            candidate_idcard=profile.id_card_raw,
            school=profile.school,
            address=f"{profile.province or ''}{profile.city or ''}{profile.address or ''}".strip() or None,
            phone=profile.phone_raw,
            email=profile.email,
            education=profile.education,
            first_name_en=profile.first_name_en,
            last_name_en=profile.last_name_en,
        )

    async def list_user_batches(self) -> list[H3cUserExamBatchResponse]:
        from app.domain.h3c.src.index import H3cBatchProduct
        async with get_db_ctx() as db:
            # ① 单产品批次（原逻辑）
            single_rows = (
                await db.execute(
                    select(H3cExamBatch, Plan, CertProduct)
                    .join(Plan, Plan.id == H3cExamBatch.plan_id)
                    .join(CertProduct, CertProduct.code == Plan.product_type)
                    .where(
                        Plan.status.in_(H3C_VISIBLE_PLAN_STATUSES),
                        Plan.product_type.is_not(None),
                        CertProduct.type == "h3c",
                        CertProduct.is_active.is_(True),
                    )
                    .order_by(Plan.sort_order.desc(), Plan.id.desc())
                )
            ).all()

            # ② 多产品批次（经 h3c_batch_product 展开，每个科目一条）
            multi_rows = (
                await db.execute(
                    select(H3cExamBatch, Plan, CertProduct, H3cBatchProduct)
                    .join(Plan, Plan.id == H3cExamBatch.plan_id)
                    .join(H3cBatchProduct, H3cBatchProduct.batch_id == H3cExamBatch.id)
                    .join(CertProduct, CertProduct.id == H3cBatchProduct.product_id)
                    .where(
                        Plan.status.in_(H3C_VISIBLE_PLAN_STATUSES),
                        Plan.product_type.is_(None),
                        CertProduct.type == "h3c",
                        CertProduct.is_active.is_(True),
                    )
                    .order_by(Plan.sort_order.desc(), Plan.id.desc(), H3cBatchProduct.id)
                )
            ).all()

            # ③ 合并
            result: list[H3cUserExamBatchResponse] = []
            for batch, plan, product in single_rows:
                occupied = await db.scalar(
                    select(func.count())
                    .select_from(Order)
                    .where(
                        Order.plan_id == plan.id,
                        Order.status.in_(("pending", "paid", "completed")),
                    )
                ) or 0
                remaining = max(0, plan.capacity - int(occupied))
                result.append(
                    H3cUserExamBatchResponse(
                        id=batch.id,
                        plan_id=plan.id,
                        certification_code=product.code,
                        name=plan.name,
                        status=plan.status,
                        apply_start=plan.apply_start,
                        apply_end=plan.apply_end,
                        exam_date=plan.exam_date,
                        remaining_count=remaining,
                        # H3C locations belong to ExamSchedule, not the batch/plan.
                        exam_location=None,
                        description=plan.description,
                        prices=[
                            {"registration_type": kind, "price_cents": (
                                product.coupon_price_cents if kind == "coupon"
                                else product.student_price_cents if kind == "student"
                                else product.full_price_cents
                            ) or 0}
                            for kind in H3C_REGISTRATION_TYPES
                        ],
                        payment_timeout_minutes=batch.payment_timeout_minutes,
                        max_material_bytes=batch.max_material_bytes,
                    )
                )
            # 多产品批次：每个科目独立一条
            for batch, plan, product, bp in multi_rows:
                occupied = await db.scalar(
                    select(func.count())
                    .select_from(Order)
                    .where(
                        Order.plan_id == plan.id,
                        Order.status.in_(("pending", "paid", "completed")),
                    )
                ) or 0
                remaining = max(0, plan.capacity - int(occupied))
                result.append(
                    H3cUserExamBatchResponse(
                        id=batch.id,
                        plan_id=plan.id,
                        plan_product_id=bp.id,
                        batch_product_id=bp.id,
                        certification_code=product.code,
                        name=plan.name,
                        status=plan.status,
                        apply_start=plan.apply_start,
                        apply_end=plan.apply_end,
                        exam_date=plan.exam_date,
                        # H3C locations belong to ExamSchedule, not the batch/plan.
                        exam_location=None,
                        description=plan.description,
                        remaining_count=remaining,
                        payment_timeout_minutes=batch.payment_timeout_minutes,
                        max_material_bytes=batch.max_material_bytes,
                        prices=[
                            {"registration_type": "coupon", "price_cents": product.coupon_price_cents or 0},
                            {"registration_type": "student", "price_cents": product.student_price_cents or 0},
                            {"registration_type": "full", "price_cents": product.full_price_cents or 0},
                        ],
                    )
                )

            return result

    async def registration_exam_options(
        self,
        batch_id: int,
        batch_product_id: int | None = None,
    ) -> dict:
        """报名阶段可选的考场计划、日期与时段（无需先通过审核）。"""
        from app.domain.exam.src.index import ExamSchedule, ExamScheduleSubject
        from app.domain.h3c.src.index import H3cBatchProduct
        from app.services.clock import db_now_utc
        from app.services.exam_booking import ExamBookingService

        async with get_db_ctx() as db:
            batch = await db.get(H3cExamBatch, batch_id)
            if batch is None:
                raise NotFoundException("H3C 考试批次")
            product_id: int | None = None
            if batch_product_id:
                batch_product = await db.get(H3cBatchProduct, batch_product_id)
                if batch_product is None or batch_product.batch_id != batch_id:
                    raise BusinessException("所选科目不在此批次中")
                product_id = batch_product.product_id
            else:
                plan = await db.get(Plan, batch.plan_id)
                if plan is not None and plan.product_type:
                    product = await db.scalar(
                        select(CertProduct).where(CertProduct.code == plan.product_type)
                    )
                    product_id = product.id if product is not None else None
            if product_id is None:
                return {"schedules": []}
            today = (await db_now_utc(db)).date()
            rows = (
                await db.execute(
                    select(ExamSchedule, ExamScheduleSubject)
                    .join(
                        ExamScheduleSubject,
                        ExamScheduleSubject.schedule_id == ExamSchedule.id,
                    )
                    .where(
                        ExamSchedule.vendor == "h3c",
                        ExamSchedule.status == "published",
                        ExamScheduleSubject.product_id == product_id,
                    )
                    .order_by(ExamSchedule.open_date_start, ExamSchedule.id)
                )
            ).all()
            schedules: list[dict] = []
            for schedule, subject in rows:
                bookable_dates = await ExamBookingService.get_bookable_dates(
                    db, schedule.id
                )
                dates: list[dict] = []
                for exam_date in bookable_dates:
                    if exam_date < today:
                        continue
                    slots = await ExamBookingService.get_slots_with_remaining(
                        db,
                        schedule.id,
                        subject.id,
                        exam_date,
                        vendor="h3c",
                    )
                    available_slots = [
                        slot for slot in slots if slot.get("remaining") != 0
                    ]
                    if available_slots:
                        dates.append(
                            {"date": exam_date.isoformat(), "slots": available_slots}
                        )
                if dates:
                    schedules.append(
                        {
                            "id": schedule.id,
                            "name": schedule.name,
                            "exam_location": schedule.exam_location,
                            "open_date_start": schedule.open_date_start.isoformat(),
                            "open_date_end": schedule.open_date_end.isoformat(),
                            "dates": dates,
                        }
                    )
            return {"schedules": schedules}

    async def upload_material(
        self,
        *,
        user_id: int,
        batch_id: int,
        material_type: str,
        filename: str,
        content_type: str | None,
        data: bytes,
    ) -> H3cMaterialUploadResponse:
        if material_type not in {"coupon_proof", "student_proof"}:
            raise ValidationException("不支持的 H3C 材料类型")
        batch = await self._get_batch(batch_id)
        key, size, digest = await self.storage.save_source(
            user_id=user_id,
            filename=filename,
            content_type=content_type,
            data=data,
            max_bytes=batch.max_material_bytes,
        )
        async with get_db_ctx() as db:
            async with db.begin():
                db.add(
                    H3cMaterialUpload(
                        user_id=user_id,
                        material_type=material_type,
                        storage_key=key,
                        original_filename=Path(filename).name,
                        size_bytes=size,
                        sha256=digest,
                    )
                )
        return H3cMaterialUploadResponse(
            material_type=material_type,
            storage_key=key,
            size_bytes=size,
            sha256=digest,
        )

    async def create_order(
        self,
        user_id: int,
        data: H3cOrderCreate,
    ) -> H3cRegistrationResponse:
        async with get_db_ctx() as db:
            async with db.begin():
                user = await db.get(User, user_id)
                if user is None or not user.is_active:
                    raise BusinessException("用户不可用")
                identity = await lock_verified_identity(db, user_id=user_id)
                assert_submitted_identity(
                    identity,
                    submitted_name=data.candidate_name,
                    submitted_id_card=data.candidate_idcard,
                )
                await ensure_accepted(
                    db,
                    user_id,
                    "cert_registration",
                    message="请先阅读并同意认证报名信息处理授权协议",
                )

                batch_plan_id = await db.scalar(
                    select(H3cExamBatch.plan_id).where(
                        H3cExamBatch.id == data.batch_id
                    )
                )
                if batch_plan_id is None:
                    raise NotFoundException("H3C 考试批次")
                # U8: 多产品批次跳过批次级查重（允许同批次报不同科目）
                # 单产品批次保留原有批次级查重
                _early_plan_type = await db.scalar(
                    select(Plan.product_type).where(Plan.id == batch_plan_id)
                )
                if _early_plan_type is not None:
                    active_candidate_id = await db.scalar(
                        select(H3cRegistration.id)
                        .where(
                            H3cRegistration.batch_id == data.batch_id,
                            H3cRegistration.candidate_idcard == identity.id_card_number,
                            H3cRegistration.status.in_(H3C_ACTIVE_STATUSES),
                        )
                        .limit(1)
                    )
                    if active_candidate_id is not None:
                        raise ConflictException("该身份证号已报名此考试批次")
                # v2 多产品：解析选中的科目（batch_product_id → product）
                from app.domain.h3c.src.index import H3cBatchProduct
                _batch_product = None
                _product = None
                # U7: 多产品批次（product_type=None）必须带 batch_product_id
                _plan_type_check = await db.scalar(
                    select(Plan.product_type).where(Plan.id == batch_plan_id)
                )
                if _plan_type_check is None and not data.batch_product_id:
                    raise BusinessException("该批次包含多个考试科目，请先选择考试科目后再提交")
                if data.batch_product_id:
                    _batch_product = await db.scalar(
                        select(H3cBatchProduct)
                        .where(
                            H3cBatchProduct.id == data.batch_product_id,
                            H3cBatchProduct.batch_id == data.batch_id,
                        )
                        .with_for_update()
                    )
                    if _batch_product is None:
                        raise BusinessException("所选科目不在此批次中")
                    _product = await db.get(CertProduct, _batch_product.product_id)
                    if _product is None:
                        raise BusinessException("科目产品不存在")

                plan = await PlanEnrollmentService().lock_enrollable_plan(
                    db,
                    plan_id=batch_plan_id,
                    user_id=user_id,
                    expected_vendor="H3C",
                )
                batch = await self._get_batch_for_update(db, data.batch_id)
                if batch.plan_id != plan.id:
                    raise ConflictException("H3C 批次与报名计划关联不一致")
                # v2 多产品：查重改为产品级（允许同批次报不同产品）
                if _batch_product is not None:
                    active_registration_id = await db.scalar(
                        select(H3cRegistration.id)
                        .where(
                            H3cRegistration.batch_product_id == _batch_product.id,
                            H3cRegistration.candidate_idcard == identity.id_card_number,
                            H3cRegistration.status.in_(H3C_ACTIVE_STATUSES),
                        )
                        .limit(1)
                    )
                    if active_registration_id is not None:
                        raise ConflictException("该身份证号已报名此科目")
                else:
                    active_registration_id = await db.scalar(
                        select(H3cRegistration.id)
                        .where(
                            H3cRegistration.batch_id == batch.id,
                            H3cRegistration.candidate_idcard == identity.id_card_number,
                            H3cRegistration.status.in_(H3C_ACTIVE_STATUSES),
                        )
                        .limit(1)
                    )
                    if active_registration_id is not None:
                        raise ConflictException("该身份证号已报名此考试批次")

                requested_keys = {
                    key: value
                    for key, value in {
                        "coupon_proof": data.coupon_proof_key,
                        "student_proof": data.student_proof_key,
                    }.items()
                    if value
                }
                if data.registration_type == "coupon" and set(requested_keys) != {"coupon_proof"}:
                    raise ValidationException("考券报名必须且只能上传优惠券证明图片")
                if data.registration_type == "student" and set(requested_keys) != {"student_proof"}:
                    raise ValidationException("学生报名必须且只能上传学生证明图片")
                if data.registration_type == "full" and requested_keys:
                    raise ValidationException("全额报名不能上传 H3C 证明材料")
                material_uploads = await self._material_uploads(
                    db,
                    user_id=user_id,
                    keys=requested_keys,
                )
                # v2 多产品：价格从产品级读取（fail-loud，不静默为 0）
                if _product is not None:
                    _price_map = {
                        "coupon": _product.coupon_price_cents,
                        "student": _product.student_price_cents,
                        "full": _product.full_price_cents,
                    }
                    _selected_price = _price_map.get(data.registration_type)
                    if _selected_price is None:
                        _type_label = {"coupon": "考券", "student": "学生", "full": "全额"}.get(data.registration_type, data.registration_type)
                        raise BusinessException(f"产品「{_product.name}」未配置{_type_label}价格，请联系管理员")
                    price_cents = _selected_price
                else:
                    # 单产品兼容：从产品级读取（不再读批次级三列）
                    _compat_product = await db.scalar(
                        select(CertProduct).where(CertProduct.code == plan.product_type)
                    ) if plan.product_type else None
                    if _compat_product is not None:
                        _compat_map = {
                            "coupon": _compat_product.coupon_price_cents,
                            "student": _compat_product.student_price_cents,
                            "full": _compat_product.full_price_cents,
                        }
                        _compat_price = _compat_map.get(data.registration_type)
                        if _compat_price is not None:
                            price_cents = _compat_price
                        else:
                            raise BusinessException(f"产品「{_compat_product.name}」未配置价格，请联系管理员")
                    else:
                        price_cents = 0
                notice_snapshot = None
                if data.notice_hash:
                    from app.services.certification_journey import confirmed_notice
                    notice_snapshot = await confirmed_notice(db, vendor="h3c", batch_id=batch.id, registration_type=data.registration_type, notice_hash=data.notice_hash)
                now = _now()
                order = Order(
                    user_id=user_id,
                    order_kind="certification",
                    product_type=_product.code if _product else plan.product_type,
                    plan_id=plan.id,
                    candidate_name=identity.real_name,
                    candidate_phone=data.phone,
                    candidate_idcard=identity.id_card_number,
                    price=price_cents,
                    status="pending",
                    out_trade_no=generate_out_trade_no("H3C"),
                    expires_at=now + timedelta(
                        minutes=batch.payment_timeout_minutes
                    ),
                    attachments=list(requested_keys.values()),
                )
                db.add(order)
                await db.flush()
                from app.services.offline_payment import OfflinePaymentService
                await OfflinePaymentService.initialize(db, order)

                registration = H3cRegistration(
                    batch_id=batch.id,
                    plan_id=plan.id,
                    batch_product_id=_batch_product.id if _batch_product else None,
                    user_id=user_id,
                    order_id=order.id,
                    registration_no="PENDING",
                    registration_type=data.registration_type,
                    status="pending_payment",
                    candidate_snapshot=self._candidate_snapshot(
                        data=data,
                        batch=batch,
                        plan=plan,
                        identity=identity,
                        product=_product,
                    ),
                    candidate_idcard=identity.id_card_number,
                )
                if notice_snapshot:
                    registration.candidate_snapshot = {**registration.candidate_snapshot, "enrollment_notice": notice_snapshot}
                db.add(registration)
                await db.flush()
                if (
                    data.exam_schedule_id is not None
                    and data.exam_slot_id is not None
                    and data.exam_date is not None
                ):
                    from app.services.exam_booking import ExamBookingService

                    await ExamBookingService.book(
                        db,
                        vendor="h3c",
                        registration_id=registration.id,
                        schedule_id=data.exam_schedule_id,
                        slot_id=data.exam_slot_id,
                        exam_date=data.exam_date,
                        allow_unapproved=True,
                    )
                registration.registration_no = (
                    f"H3C-{data.registration_type.upper()}-{registration.id:08d}"
                )
                # Lock the synchronized inventory account only after Plan ->
                # Batch -> Order -> Registration, then bind material versions.
                inventory_change = await lock_inventory(
                    db,
                    inventory_type="h3c_batch",
                    ref_code=f"h3c-batch-{batch.id}",
                )
                order.inventory_id = inventory_change.inventory_id
                add_inventory_record(
                    db,
                    change=inventory_change,
                    order_id=order.id,
                    action=INVENTORY_LOCK_ACTION,
                    reason="h3c_order_created",
                )
                for material_type, upload in material_uploads.items():
                    db.add(
                        H3cMaterial(
                            registration_id=registration.id,
                            material_type=material_type,
                            version_no=1,
                            storage_key=upload.storage_key,
                            original_filename=upload.original_filename,
                            size_bytes=upload.size_bytes,
                            sha256=upload.sha256,
                            uploaded_at=now,
                        )
                    )
                await db.flush()
                current_materials = (
                    await db.execute(
                        select(H3cMaterial).where(
                            H3cMaterial.registration_id == registration.id,
                            H3cMaterial.is_current.is_(True),
                        )
                    )
                ).scalars().all()

                if price_cents == 0:
                    apply_order_status_transition(order, "completed")
                    order.paid_at = now
                    order.expires_at = None
                    await confirm_inventory_sale(db, order, reason="h3c_zero_price_order")
                    registration.status = "pending_review"
                db.add(H3cRegistrationVersion(
                    registration_id=registration.id,
                    version_no=1,
                    candidate_snapshot=registration.candidate_snapshot,
                    material_versions={
                        row.material_type: {
                            "material_id": row.id,
                            "version_no": row.version_no,
                            "sha256": row.sha256,
                        }
                        for row in current_materials
                    },
                    source="initial",
                    submitted_at=now,
                    is_current=True,
                ))
                await db.flush()
            return await self.get_registration(user_id, registration.id)

    @staticmethod
    def _validate_material_ownership(
        *,
        user_id: int,
        registration_type: str,
        coupon_proof_key: str | None,
        student_proof_key: str | None,
    ) -> dict[str, str]:
        result: dict[str, str] = {}
        if registration_type == "coupon" and coupon_proof_key:
            assert_owned_source_key(user_id, coupon_proof_key)
            result["coupon_proof"] = coupon_proof_key
        if registration_type == "student" and student_proof_key:
            assert_owned_source_key(user_id, student_proof_key)
            result["student_proof"] = student_proof_key
        return result

    @staticmethod
    def _candidate_snapshot(
        *,
        data: H3cOrderCreate,
        batch: H3cExamBatch,
        plan: Plan,
        identity: UserRealname,
        product=None,
    ) -> dict:
        return {
            "candidate_name": identity.real_name,
            "gender": identity.gender or data.gender,
            "candidate_idcard": identity.id_card_number,
            "school": data.school,
            "address": data.address,
            "phone": data.phone,
            "email": data.email,
            "education": data.education,
            "first_name_en": data.first_name_en,
            "last_name_en": data.last_name_en,
            "coupon_code": data.coupon_code,
            "verify_code": data.verify_code,
            **({"student_verification_method": data.student_verification_method}
               if data.registration_type == "student" else {}),
            "birth_date": _birth_date_from_idcard(identity.id_card_number),
            "identity_verification": verified_identity_snapshot(identity),
            "candidate_no": None,
            "exam_code": product.code if product is not None else batch.exam_code,
            "exam_datetime": plan.exam_date.isoformat() if plan.exam_date else None,
            "country": "CHN",
            "language": "CHS",
            "identity_tag": _extract_identity_tag(product) if product is not None else batch.identity_tag,
            "training_org": batch.training_org,
            "training_teacher": batch.training_teacher,
            "training_address": batch.training_address,
            "training_start": batch.training_start.isoformat() if batch.training_start else None,
            "training_end": batch.training_end.isoformat() if batch.training_end else None,
        }

    async def list_registrations(
        self,
        user_id: int,
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedData[H3cRegistrationResponse]:
        async with get_db_ctx() as db:
            base = select(H3cRegistration).where(H3cRegistration.user_id == user_id)
            total = await db.scalar(select(func.count()).select_from(base.subquery())) or 0
            rows = (
                await db.execute(
                    base.order_by(H3cRegistration.id.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            ).scalars().all()
            return PaginatedData(
                items=[await self._response(db, row) for row in rows],
                total=int(total),
                page=page,
                page_size=page_size,
            )

    async def list_admin_registrations(
        self,
        *,
        batch_id: int | None = None,
        registration_type: str | None = None,
        status: str | None = None,
        payment_state: str | None = None,
        keyword: str | None = None,
        registration_ids: list[int] | None = None,
        has_valid_export: bool | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedData[H3cRegistrationResponse]:
        async with get_db_ctx() as db:
            base = select(H3cRegistration)
            if payment_state:
                from app.services.registration_payment_guard import payment_filter
                from app.domain.order.src.index import Order
                base = base.join(Order, Order.id == H3cRegistration.order_id).where(payment_filter(payment_state))
            if batch_id is not None:
                base = base.where(H3cRegistration.batch_id == batch_id)
            if registration_type:
                base = base.where(H3cRegistration.registration_type == registration_type)
            if status:
                base = base.where(H3cRegistration.status == status)
            if registration_ids is not None:
                base = base.where(H3cRegistration.id.in_(registration_ids))
            if keyword:
                pattern = f"%{keyword.strip()}%"
                base = base.where(
                    or_(
                        H3cRegistration.registration_no.ilike(pattern),
                        H3cRegistration.candidate_snapshot["candidate_name"].astext.ilike(pattern),
                    )
                )
            if has_valid_export is not None:
                valid_export_exists = (
                    select(H3cExportItem.id)
                    .join(H3cExportJob, H3cExportJob.id == H3cExportItem.job_id)
                    .where(
                        H3cExportItem.registration_id == H3cRegistration.id,
                        H3cExportItem.is_valid.is_(True),
                        H3cExportJob.status == "succeeded",
                    )
                    .exists()
                )
                base = base.where(
                    valid_export_exists if has_valid_export else ~valid_export_exists
                )
            total = await db.scalar(select(func.count()).select_from(base.subquery())) or 0
            rows = (
                await db.execute(
                    base.order_by(H3cRegistration.id.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            ).scalars().all()
            return PaginatedData(
                items=[await self._response(db, row) for row in rows],
                total=int(total),
                page=page,
                page_size=page_size,
            )

    async def get_registration(
        self,
        user_id: int,
        registration_id: int,
    ) -> H3cRegistrationResponse:
        async with get_db_ctx() as db:
            registration = await self._get_user_registration(db, user_id, registration_id)
            return await self._response(db, registration)

    async def cancel_pending_payment(self, user_id: int, registration_id: int) -> H3cRegistrationResponse:
        async with get_db_ctx() as db:
            async with db.begin():
                order_id = await db.scalar(
                    select(H3cRegistration.order_id).where(
                        H3cRegistration.id == registration_id,
                        H3cRegistration.user_id == user_id,
                    )
                )
                if order_id is None:
                    raise NotFoundException("H3C 报名")
                order = await db.scalar(
                    select(Order).where(Order.id == order_id).with_for_update()
                )
                registration = await db.scalar(
                    select(H3cRegistration)
                    .where(
                        H3cRegistration.id == registration_id,
                        H3cRegistration.user_id == user_id,
                    )
                    .with_for_update()
                )
                if registration is None or order is None:
                    raise NotFoundException("H3C 报名")
                if registration.status != "pending_payment":
                    raise ConflictException("仅待支付报名可以取消")
                if order is None or order.status != "pending":
                    raise ConflictException("订单状态不允许取消")
                from app.services.offline_payment import assert_cancellable
                assert_cancellable(order)
                apply_order_status_transition(order, "closed")
                order.closed_at = _now()
                order.close_reason = "user_cancelled"
                await release_inventory_lock(db, order, reason="user_cancelled")
                registration.status = "cancelled"
                registration.closed_at = order.closed_at
                registration.close_reason = "user_cancelled"
            return await self.get_registration(user_id, registration_id)

    async def resubmit_materials(
        self,
        user_id: int,
        registration_id: int,
        data: H3cResubmissionCreate,
    ) -> H3cRegistrationResponse:
        data = H3cResubmissionCreate.model_validate(data)
        async with get_db_ctx() as db:
            async with db.begin():
                unresolved = await db.scalar(
                    select(H3cRegistration).where(
                        H3cRegistration.id == registration_id,
                        H3cRegistration.user_id == user_id,
                    )
                )
                if unresolved is None:
                    raise NotFoundException("H3C 报名")
                batch = await self._get_batch_for_update(db, unresolved.batch_id)
                order = await db.scalar(
                    select(Order).where(Order.id == unresolved.order_id).with_for_update()
                )
                registration = await db.scalar(
                    select(H3cRegistration)
                    .where(
                        H3cRegistration.id == registration_id,
                        H3cRegistration.user_id == user_id,
                    )
                    .with_for_update()
                )
                if registration is None or order is None:
                    raise NotFoundException("H3C 报名")
                if registration.batch_id != batch.id or registration.order_id != order.id:
                    raise ConflictException("H3C 报名关联记录不一致")
                if registration.status != "rejected_awaiting_resubmission":
                    raise ConflictException("当前报名状态不能补正")
                now = _now()
                if registration.resubmission_count >= batch.max_resubmissions:
                    raise ConflictException("补正次数已用完")
                due_at = _utc(registration.resubmission_due_at)
                if due_at is not None and now > due_at:
                    raise ConflictException("补正已超时，请等待退款处理")

                correction = await db.scalar(
                    select(H3cCorrectionRequest)
                    .where(
                        H3cCorrectionRequest.registration_id == registration.id,
                        H3cCorrectionRequest.status == "pending",
                    )
                    .with_for_update()
                )
                if correction is None:
                    raise ConflictException("未找到待补正请求")

                allowed_fields, allowed_materials = student_correction_scope(
                    registration.registration_type, correction.allowed_fields, correction.allowed_material_types,
                )
                submitted_fields = {
                    key: value
                    for key, value in {
                        "phone": data.phone,
                        "email": data.email,
                        "school": data.school,
                        "address": data.address,
                        "verify_code": data.verify_code,
                        "student_verification_method": data.student_verification_method,
                    }.items()
                    if value is not None or (
                        key == "verify_code" and key in data.model_fields_set
                        and registration.registration_type == "student" and key in allowed_fields
                    )
                }
                submitted_materials = {
                    key: value
                    for key, value in {
                        "coupon_proof": data.coupon_proof_key,
                        "student_proof": data.student_proof_key,
                    }.items()
                    if value
                }
                if not set(submitted_fields).issubset(H3C_CORRECTABLE_FIELDS):
                    raise ValidationException("包含不允许补正的 H3C 字段")
                if set(submitted_fields) != allowed_fields:
                    raise ValidationException("请且只能提交管理员允许修改的信息")
                if set(submitted_materials) != allowed_materials:
                    raise ValidationException("请且只能重新上传管理员指定材料")
                if set(submitted_fields) & {"verify_code", "student_verification_method"} and registration.registration_type != "student":
                    raise ValidationException("仅学生报名允许补正学籍验证码")

                snapshot = dict(registration.candidate_snapshot or {})
                snapshot.update(submitted_fields)
                if "student_verification_method" in submitted_fields:
                    try:
                        qualification = H3cStudentQualification.model_validate({
                            **snapshot, "student_proof_key": submitted_materials.get("student_proof"),
                        })
                    except PydanticValidationError as exc:
                        raise ValidationException(exc.errors()[0]["msg"].removeprefix("Value error, ")) from exc
                    if qualification.student_verification_method == "stamped_certificate" and data.verify_code is not None:
                        raise ValidationException("切换为盖章学籍证时须显式清空验证码")
                    if "verify_code" not in data.model_fields_set:
                        raise ValidationException("请明确提交本次核验方式对应的验证码或空值")
                for key, value in submitted_materials.items():
                    upload_rows = await self._material_uploads(
                        db, user_id=user_id, keys={key: value}
                    )
                    upload = upload_rows[key]
                    old_rows = (
                        await db.execute(
                            select(H3cMaterial)
                            .where(
                                H3cMaterial.registration_id == registration.id,
                                H3cMaterial.material_type == key,
                                H3cMaterial.is_current.is_(True),
                            )
                            .with_for_update()
                        )
                    ).scalars().all()
                    previous_method = (registration.candidate_snapshot or {}).get("student_verification_method") or "online_code"
                    if key == "student_proof" and snapshot.get("student_verification_method") != previous_method and any(
                        old.storage_key == value for old in old_rows
                    ):
                        raise ValidationException("切换核验方式后请重新上传对应材料")
                    for old in old_rows:
                        old.is_current = False
                    next_material_version = 1 + len(
                        (
                            await db.execute(
                                select(H3cMaterial.id).where(
                                    H3cMaterial.registration_id == registration.id,
                                    H3cMaterial.material_type == key,
                                )
                            )
                        ).scalars().all()
                    )
                    db.add(
                        H3cMaterial(
                            registration_id=registration.id,
                            material_type=key,
                            version_no=next_material_version,
                            storage_key=upload.storage_key,
                            original_filename=upload.original_filename,
                            size_bytes=upload.size_bytes,
                            sha256=upload.sha256,
                            uploaded_at=now,
                        )
                    )

                current_version = await db.scalar(
                    select(H3cRegistrationVersion)
                    .where(
                        H3cRegistrationVersion.registration_id == registration.id,
                        H3cRegistrationVersion.is_current.is_(True),
                    )
                    .with_for_update()
                )
                if current_version is None:
                    current_version = H3cRegistrationVersion(
                        registration_id=registration.id,
                        version_no=1,
                        candidate_snapshot=dict(registration.candidate_snapshot or {}),
                        material_versions={},
                        source="initial",
                        submitted_at=registration.created_at or now,
                        is_current=True,
                    )
                    db.add(current_version)
                    await db.flush()
                current_version.is_current = False
                current_version.superseded_at = now
                next_version_no = current_version.version_no + 1
                await db.flush()
                current_materials = (
                    await db.execute(
                        select(H3cMaterial).where(
                            H3cMaterial.registration_id == registration.id,
                            H3cMaterial.is_current.is_(True),
                        )
                    )
                ).scalars().all()
                new_version = H3cRegistrationVersion(
                    registration_id=registration.id,
                    version_no=next_version_no,
                    candidate_snapshot=snapshot,
                    material_versions={
                        row.material_type: {
                            "material_id": row.id,
                            "version_no": row.version_no,
                            "sha256": row.sha256,
                        }
                        for row in current_materials
                    },
                    source="user_resubmission",
                    submitted_at=now,
                    is_current=True,
                )
                db.add(new_version)
                await db.flush()

                correction.status = "submitted"
                correction.submitted_version_id = new_version.id
                correction.submitted_at = now
                registration.candidate_snapshot = snapshot
                registration.resubmission_count += 1
                registration.resubmission_due_at = None
                registration.status = "pending_review"
                await db.execute(
                    sa_update(H3cExportItem)
                    .where(
                        H3cExportItem.registration_id == registration.id,
                        H3cExportItem.is_valid.is_(True),
                    )
                    .values(
                        is_valid=False,
                        invalidated_at=now,
                        invalidated_reason="new_registration_version",
                    )
                )
            return await self.get_registration(user_id, registration_id)

    async def review(
        self,
        *,
        admin_id: int,
        registration_id: int,
        decision_data: H3cReviewDecision,
    ) -> H3cRegistrationResponse:
        decision_data = H3cReviewDecision.model_validate(decision_data)
        async with get_db_ctx() as db:
            async with db.begin():
                unresolved = await db.scalar(
                    select(H3cRegistration).where(
                        H3cRegistration.id == registration_id
                    )
                )
                if unresolved is None:
                    raise NotFoundException("H3C 报名")
                batch = await self._get_batch_for_update(db, unresolved.batch_id)
                order = await db.scalar(
                    select(Order).where(Order.id == unresolved.order_id).with_for_update()
                )
                if order is None:
                    raise ConflictException("H3C 报名缺少订单")
                registration = await db.scalar(
                    select(H3cRegistration)
                    .where(H3cRegistration.id == registration_id)
                    .with_for_update()
                )
                if registration is None:
                    raise NotFoundException("H3C 报名")
                if (
                    registration.batch_id != batch.id
                    or registration.order_id != order.id
                ):
                    raise ConflictException("H3C 报名关联记录不一致")
                await require_review_payment(db, order, registration)
                if registration.status not in {"pending_review", "approved"}:
                    raise ConflictException("当前报名状态不能审核")
                now = _now()
                current_material_ids = (
                    await db.execute(
                        select(H3cMaterial.id).where(
                            H3cMaterial.registration_id == registration.id,
                            H3cMaterial.is_current.is_(True),
                        )
                    )
                ).scalars().all()
                review = H3cReview(
                    registration_id=registration.id,
                    decision=decision_data.decision,
                    reason_code=decision_data.reason_code,
                    reason_detail=decision_data.reason_detail,
                    rejected_material_types=decision_data.rejected_material_types or None,
                    material_version_ids=[int(value) for value in current_material_ids],
                    reviewer_admin_id=admin_id,
                    review_scope="info",
                    reviewed_at=now,
                )
                db.add(review)
                await db.flush()
                registration.last_reviewed_at = now
                if decision_data.decision == "approved":
                    registration.status = "approved"
                    registration.approved_at = now
                    registration.resubmission_due_at = None
                else:
                    field_scope, material_scope = student_correction_scope(
                        registration.registration_type, decision_data.allowed_fields,
                        decision_data.rejected_material_types,
                    )
                    allowed_fields, allowed_materials = sorted(field_scope), sorted(material_scope)
                    if field_scope & {"verify_code", "student_verification_method"} and registration.registration_type != "student":
                        raise ValidationException("仅学生报名允许补正学生核验信息")
                    if any(
                        key == "coupon_proof" and registration.registration_type != "coupon"
                        for key in allowed_materials
                    ) or any(
                        key == "student_proof" and registration.registration_type != "student"
                        for key in allowed_materials
                    ):
                        raise ValidationException("补正材料类型与报名类型不匹配")
                    if not set(allowed_fields).issubset(H3C_CORRECTABLE_FIELDS):
                        raise ValidationException("包含不允许补正的 H3C 字段")
                    registration.rejection_count += 1
                    if registration.resubmission_count < batch.max_resubmissions:
                        registration.status = "rejected_awaiting_resubmission"
                        registration.resubmission_due_at = now + timedelta(
                            hours=batch.resubmission_window_hours
                        )
                        db.add(H3cCorrectionRequest(
                            registration_id=registration.id,
                            review_id=review.id,
                            allowed_fields=allowed_fields,
                            allowed_material_types=allowed_materials or None,
                            reason_code=decision_data.reason_code or "review_rejected",
                            reason_detail=decision_data.reason_detail,
                            due_at=registration.resubmission_due_at,
                            status="pending",
                            created_by_admin_id=admin_id,
                        ))
                    else:
                        registration.status = "pending_refund_confirmation"
                        registration.resubmission_due_at = None
                        await self._create_refund_request(
                            db,
                            registration=registration,
                            request_kind="review_failed",
                            reason_code=decision_data.reason_code or "review_rejected",
                            reason_detail=decision_data.reason_detail,
                            admin_id=None,
                        )
            # Best-effort subscribe message notification on approval.
            if decision_data.decision == "approved":
                try:
                    await self._send_approved_notification(registration_id)
                except Exception:
                    pass  # Notification failure must not block review approval.
            return await self._admin_registration(registration_id)

    async def reject_and_refund(
        self,
        *,
        admin_id: int,
        registration_id: int,
        data: H3cRejectRefundRequest,
        approve_refund: bool = True,
    ) -> H3cRegistrationResponse:
        """Authorize a dedicated H3C refund without waiting for WeChat Pay."""
        async with get_db_ctx() as db:
            async with db.begin():
                unresolved = await db.scalar(
                    select(H3cRegistration).where(H3cRegistration.id == registration_id)
                )
                if unresolved is None:
                    raise NotFoundException("H3C 报名")
                batch = await self._get_batch_for_update(db, unresolved.batch_id)
                order = await db.scalar(
                    select(Order).where(Order.id == unresolved.order_id).with_for_update()
                )
                registration = await db.scalar(
                    select(H3cRegistration)
                    .where(H3cRegistration.id == registration_id)
                    .with_for_update()
                )
                if registration is None or order is None:
                    raise NotFoundException("H3C 报名")
                if (
                    registration.batch_id != batch.id
                    or registration.order_id != order.id
                ):
                    raise ConflictException("H3C 报名关联记录不一致")
                if registration.status not in {
                    "pending_review", "approved", "rejected_awaiting_resubmission"
                }:
                    raise ConflictException("当前报名状态不能拒绝并退款")
                if order.status not in {"paid", "completed"}:
                    raise ConflictException("H3C 订单不是可退款状态")

                now = _now()
                review = H3cReview(
                    registration_id=registration.id,
                    decision="rejected_refund",
                    reason_code=data.reason_code,
                    reason_detail=data.reason_detail,
                    reviewer_admin_id=admin_id,
                    review_scope="info",
                    reviewed_at=now,
                )
                db.add(review)
                refund = await self._create_refund_request(
                    db,
                    registration=registration,
                    request_kind="review_failed",
                    reason_code=data.reason_code,
                    reason_detail=data.reason_detail,
                    admin_id=admin_id,
                )
                if not approve_refund:
                    await db.flush()
                if approve_refund and refund.status != "succeeded":
                    await db.flush()
                    refund.status = "approved"
                    refund.approved_by_admin_id = admin_id
                    refund.approved_at = now
                    refund.last_error = None
                    refund.out_refund_no = f"H3RF{refund.id:028d}"
                registration.last_reviewed_at = now
                registration.status = (
                    "refund_processing"
                    if approve_refund or refund.status != "requested"
                    else "pending_refund_confirmation"
                )
                registration.resubmission_due_at = None
                registration.close_reason = (
                    "refund_authorized" if approve_refund else "refund_requested"
                )
            return await self._admin_registration(registration_id)

    async def close_registration(
        self,
        *,
        admin_id: int,
        registration_id: int,
        reason: str,
    ) -> H3cRegistrationResponse:
        async with get_db_ctx() as db:
            async with db.begin():
                order_id = await db.scalar(
                    select(H3cRegistration.order_id).where(
                        H3cRegistration.id == registration_id
                    )
                )
                if order_id is None:
                    raise NotFoundException("H3C 报名")
                order = await db.scalar(
                    select(Order).where(Order.id == order_id).with_for_update()
                )
                registration = await db.scalar(
                    select(H3cRegistration)
                    .where(H3cRegistration.id == registration_id)
                    .with_for_update()
                )
                if registration is None:
                    raise NotFoundException("H3C 报名")
                if order is None or registration.order_id != order.id:
                    raise ConflictException("H3C 报名缺少订单")
                if registration.status in {"cancelled", "refunded_closed", "refund_processing"}:
                    raise ConflictException("当前 H3C 报名状态不能关闭")
                now = _now()
                if order.status == "pending":
                    from app.services.offline_payment import assert_cancellable
                    assert_cancellable(order)
                    apply_order_status_transition(order, "closed")
                    order.closed_at = now
                    order.close_reason = "admin_closed"
                    await release_inventory_lock(db, order, reason="admin_closed")
                    registration.status = "cancelled"
                else:
                    registration.status = "pending_refund_confirmation"
                    await self._create_refund_request(
                        db,
                        registration=registration,
                        request_kind="exception_close",
                        reason_code="admin_exception_close",
                        reason_detail=reason,
                        admin_id=admin_id,
                    )
                registration.resubmission_due_at = None
                registration.closed_at = now
                registration.close_reason = "admin_closed"
            return await self._admin_registration(registration_id)

    async def _send_approved_notification(self, registration_id: int) -> None:
        """Best-effort WeChat subscribe message for approved H3C registrations."""
        template_id = settings.WECHAT_SUBSCRIBE_APPROVED_TEMPLATE_ID
        if not template_id:
            return
        async with get_db_ctx() as db:
            registration = await db.get(H3cRegistration, registration_id)
            if registration is None or registration.status != "approved":
                return
            user = await db.get(User, registration.user_id)
            plan = await db.get(Plan, registration.plan_id)
            if user is None:
                return
            exam_date_str = plan.exam_date.strftime("%Y年%m月%d日 %H:%M") if plan and plan.exam_date else "待通知"
            # The authoritative location is selected when the candidate books an
            # ExamSchedule; do not leak the legacy plan-level location here.
            exam_location = "以考试预约结果为准"
            data = {
                "thing1": {"value": "H3C认证报名审核通过"},
                "thing2": {"value": exam_location[:20]},
                "time3": {"value": exam_date_str},
                "thing4": {"value": registration.registration_no},
            }
            await WechatClient().send_subscribe_message(
                openid=user.openid,
                template_id=template_id,
                data=data,
                page=f"pages/mine/registrations",
            )

    async def _admin_registration(self, registration_id: int) -> H3cRegistrationResponse:
        async with get_db_ctx() as db:
            registration = await db.get(H3cRegistration, registration_id)
            if registration is None:
                raise NotFoundException("H3C 报名")
            return await self._response(db, registration)

    async def process_resubmission_timeouts(self, *, limit: int = 100) -> int:
        now = _now()
        processed = 0
        async with get_db_ctx() as db:
            rows = (
                await db.execute(
                    select(Order.id, H3cRegistration.id)
                    .join(H3cRegistration, H3cRegistration.order_id == Order.id)
                    .where(
                        H3cRegistration.status == "rejected_awaiting_resubmission",
                        H3cRegistration.resubmission_due_at.is_not(None),
                        H3cRegistration.resubmission_due_at <= now,
                    )
                    .order_by(Order.id)
                    .limit(limit)
                )
            ).all()
            for order_id, registration_id in rows:
                order = await db.scalar(
                    select(Order)
                    .where(Order.id == order_id)
                    .with_for_update(skip_locked=True)
                )
                if order is None:
                    continue
                registration = await db.scalar(
                    select(H3cRegistration)
                    .where(H3cRegistration.id == registration_id)
                    .with_for_update(skip_locked=True)
                )
                if (
                    registration is None
                    or registration.status != "rejected_awaiting_resubmission"
                    or registration.resubmission_due_at is None
                    or registration.resubmission_due_at > now
                ):
                    continue
                registration.status = "pending_refund_confirmation"
                registration.resubmission_due_at = None
                await db.execute(
                    sa_update(H3cCorrectionRequest)
                    .where(
                        H3cCorrectionRequest.registration_id == registration.id,
                        H3cCorrectionRequest.status == "pending",
                    )
                    .values(status="expired")
                )
                await self._create_refund_request(
                    db,
                    registration=registration,
                    request_kind="review_failed",
                    reason_code="resubmission_timeout",
                    reason_detail="用户超时未重新提交 H3C 证明材料",
                    admin_id=None,
                )
                processed += 1
            await db.commit()
        return processed

    @staticmethod
    async def _material_uploads(
        db: AsyncSession,
        *,
        user_id: int,
        keys: dict[str, str | None],
    ) -> dict[str, H3cMaterialUpload]:
        cleaned = {key: value for key, value in keys.items() if value}
        if not cleaned:
            return {}
        rows = (
            await db.execute(
                select(H3cMaterialUpload).where(
                    H3cMaterialUpload.user_id == user_id,
                    H3cMaterialUpload.storage_key.in_(cleaned.values()),
                )
            )
        ).scalars().all()
        by_key = {row.storage_key: row for row in rows}
        result: dict[str, H3cMaterialUpload] = {}
        for material_type, key in cleaned.items():
            assert_owned_source_key(user_id, key)
            row = by_key.get(key)
            if row is None:
                raise ValidationException("H3C 材料不存在，请重新上传")
            if row.material_type != material_type:
                raise ValidationException("H3C 材料类型不匹配")
            result[material_type] = row
        if len(result) != len(cleaned):
            raise ValidationException("H3C 材料不存在，请重新上传")
        return result

    @staticmethod
    async def _create_refund_request(
        db: AsyncSession,
        *,
        registration: H3cRegistration,
        request_kind: str,
        reason_code: str,
        reason_detail: str | None,
        admin_id: int | None,
    ) -> H3cRefundRequest:
        existing_id = await db.scalar(
            select(H3cRefundRequest.id)
            .where(
                H3cRefundRequest.registration_id == registration.id,
                H3cRefundRequest.status.in_(("requested", "approved", "processing", "failed")),
            )
            .limit(1)
        )
        if existing_id is not None:
            return await db.get(H3cRefundRequest, existing_id)
        order = await db.get(Order, registration.order_id)
        plan = await db.get(Plan, registration.plan_id)
        if order is None:
            raise ConflictException("H3C 报名缺少订单")
        refund = H3cRefundRequest(
            registration_id=registration.id,
            order_id=registration.order_id,
            user_id=registration.user_id,
            request_kind=request_kind,
            reason_code=reason_code,
            reason_detail=reason_detail,
            amount_cents=order.price,
            requested_by_admin_id=admin_id,
            requested_scope="info",
            requested_at=_now(),
        )
        db.add(refund)
        return refund

    async def on_order_paid(self, db: AsyncSession, order: Order) -> bool:
        registration = await db.scalar(
            select(H3cRegistration)
            .where(H3cRegistration.order_id == order.id)
            .with_for_update()
        )
        if registration is None or registration.status != "pending_payment":
            return False
        registration.status = "pending_review"
        return True

    async def on_order_closed(self, db: AsyncSession, order: Order) -> bool:
        registration = await db.scalar(
            select(H3cRegistration)
            .where(H3cRegistration.order_id == order.id)
            .with_for_update()
        )
        if registration is None or registration.status != "pending_payment":
            return False
        from app.services.exam_booking import ExamBookingService

        await ExamBookingService.cancel_active_for(db, "h3c", registration.id)
        registration.status = "cancelled"
        registration.closed_at = order.closed_at or _now()
        registration.close_reason = order.close_reason or "order_closed"
        return True

    async def _response(
        self,
        db: AsyncSession,
        registration: H3cRegistration,
    ) -> H3cRegistrationResponse:
        order = await db.get(Order, registration.order_id)
        plan = await db.get(Plan, registration.plan_id)
        consultation_group = (
            await ConsultationGroupService.get_user_group(
                db,
                plan=plan,
                registration_status=registration.status,
            )
            if plan is not None
            else None
        )
        active_refund = await db.scalar(
            select(H3cRefundRequest)
            .where(
                H3cRefundRequest.registration_id == registration.id,
                H3cRefundRequest.status.in_(
                    ("requested", "approved", "processing", "failed")
                ),
            )
            .order_by(H3cRefundRequest.id.desc())
            .limit(1)
        )
        materials = (
            await db.execute(
                select(H3cMaterial)
                .where(H3cMaterial.registration_id == registration.id)
                .order_by(H3cMaterial.material_type, H3cMaterial.version_no)
            )
        ).scalars().all()
        latest_review = await db.scalar(
            select(H3cReview)
            .where(H3cReview.registration_id == registration.id)
            .order_by(H3cReview.id.desc())
            .limit(1)
        )
        pending_correction = await db.scalar(
            select(H3cCorrectionRequest)
            .where(
                H3cCorrectionRequest.registration_id == registration.id,
                H3cCorrectionRequest.status == "pending",
            )
            .limit(1)
        )
        versions = (
            await db.execute(
                select(H3cRegistrationVersion)
                .where(H3cRegistrationVersion.registration_id == registration.id)
                .order_by(H3cRegistrationVersion.version_no.desc())
            )
        ).scalars().all()
        final_export_row = (
            await db.execute(
                select(H3cExportItem, H3cExportJob)
            .join(H3cExportJob, H3cExportJob.id == H3cExportItem.job_id)
            .where(
                H3cExportItem.registration_id == registration.id,
                H3cExportItem.is_valid.is_(True),
                H3cExportJob.status == "succeeded",
            )
            .order_by(H3cExportItem.id.desc())
            .limit(1)
            )
        ).first()
        final_export_item = final_export_row[0] if final_export_row else None
        final_export_job = final_export_row[1] if final_export_row else None
        current_version = next(
            (version for version in versions if version.is_current), None
        )
        if registration.status == "final_approved":
            final_review_ready, final_review_block_reason = False, "已终审通过"
        elif registration.status != "approved":
            final_review_ready, final_review_block_reason = False, "仅初审通过人员可终审"
        elif final_export_item is None or final_export_job is None:
            final_review_ready, final_review_block_reason = False, "缺少成功导出版本"
        elif not final_export_item.is_valid:
            final_review_ready, final_review_block_reason = (
                False,
                final_export_item.invalidated_reason or "导出版本已失效",
            )
        elif final_export_job.status != "succeeded":
            final_review_ready, final_review_block_reason = False, "导出任务未成功"
        elif (
            current_version is None
            or final_export_item.registration_version_id != current_version.id
        ):
            final_review_ready, final_review_block_reason = False, "导出版本与当前报名版本不一致"
        else:
            final_review_ready, final_review_block_reason = True, None

        async def preview(material: H3cMaterial) -> str | None:
            if not material.is_current:
                return None
            try:
                return await self.storage.signed_get_url(material.storage_key)
            except Exception:
                return None

        material_responses = [
            H3cMaterialResponse(
                id=material.id,
                material_type=material.material_type,
                version_no=material.version_no,
                storage_key=material.storage_key,
                preview_url=await preview(material),
                original_filename=material.original_filename,
                size_bytes=material.size_bytes,
                sha256=material.sha256,
                is_current=material.is_current,
                uploaded_at=material.uploaded_at,
            )
            for material in materials
        ]
        payment = await payment_summary(db, order, registration)
        if not payment.review_payment_allowed:
            final_review_ready, final_review_block_reason = False, payment.review_block_reason
        pending_correction_response = None
        if pending_correction is not None:
            fields, materials = student_correction_scope(
                registration.registration_type, pending_correction.allowed_fields,
                pending_correction.allowed_material_types,
            )
            pending_correction_response = H3cCorrectionRequestResponse.model_validate(pending_correction).model_copy(
                update={"allowed_fields": sorted(fields), "allowed_material_types": sorted(materials)},
            )
        return H3cRegistrationResponse(
            payment_summary=payment,
            id=registration.id,
            registration_no=registration.registration_no,
            batch_id=registration.batch_id,
            plan_id=registration.plan_id,
            order_id=registration.order_id,
            registration_type=registration.registration_type,
            status=registration.status,
            consultation_group=consultation_group,
            active_refund=(
                H3cRegistrationRefundSummary.model_validate(active_refund)
                if active_refund is not None
                else None
            ),
            candidate_snapshot=registration.candidate_snapshot,
            order_status=order.status if order else "",
            price_cents=order.price if order else 0,
            out_trade_no=order.out_trade_no if order else None,
            paid_at=order.paid_at if order else None,
            resubmission_count=registration.resubmission_count,
            rejection_count=registration.rejection_count,
            resubmission_due_at=registration.resubmission_due_at,
            last_reviewed_at=registration.last_reviewed_at,
            approved_at=registration.approved_at,
            exam_date=plan.exam_date if plan else None,
            # Keep the legacy response shape while directing users to booking.
            exam_location=None,
            materials=material_responses,
            latest_review=(
                H3cReviewResponse.model_validate(latest_review)
                if latest_review is not None
                else None
            ),
            pending_correction=pending_correction_response,
            versions=[
                H3cRegistrationVersionResponse.model_validate(row)
                for row in versions
            ],
            final_export_item_id=final_export_item.id if final_export_item else None,
            latest_valid_export_job_id=final_export_job.id if final_export_job else None,
            latest_valid_export_finished_at=final_export_job.finished_at if final_export_job else None,
            final_review_ready=final_review_ready,
            final_review_block_reason=final_review_block_reason,
            created_at=registration.created_at,
            updated_at=registration.updated_at,
        )

    async def _get_batch(self, batch_id: int) -> H3cExamBatch:
        async with get_db_ctx() as db:
            return await self._get_batch_for_update(db, batch_id, for_update=False)

    @staticmethod
    async def _get_batch_for_update(
        db: AsyncSession,
        batch_id: int,
        *,
        for_update: bool = True,
    ) -> H3cExamBatch:
        stmt = select(H3cExamBatch).where(H3cExamBatch.id == batch_id)
        if for_update:
            stmt = stmt.with_for_update()
        batch = await db.scalar(stmt)
        if batch is None:
            raise NotFoundException("H3C 考试批次")
        return batch

    @staticmethod
    async def _get_user_registration(
        db: AsyncSession,
        user_id: int,
        registration_id: int,
    ) -> H3cRegistration:
        registration = await db.scalar(
            select(H3cRegistration).where(
                H3cRegistration.id == registration_id,
                H3cRegistration.user_id == user_id,
            )
        )
        if registration is None:
            raise NotFoundException("H3C 报名")
        return registration


async def h3c_registration_worker_loop(
    service: H3cRegistrationService | None = None,
) -> None:
    active_service = service or H3cRegistrationService()
    while True:
        try:
            await active_service.process_resubmission_timeouts()
        except Exception:
            await asyncio.sleep(5)
        await asyncio.sleep(30)
