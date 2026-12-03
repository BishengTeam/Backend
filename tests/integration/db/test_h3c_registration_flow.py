import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


pytestmark = [pytest.mark.integration_db, pytest.mark.asyncio]


@pytest.fixture
async def context(monkeypatch):
    url = os.environ["TEST_DATABASE_URL"]
    engine = create_async_engine(url, pool_size=4, max_overflow=4)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    prefix = f"h3cflow_{uuid4().hex[:12]}"

    @asynccontextmanager
    async def db_ctx():
        async with factory() as session:
            yield session

    import app.services.h3c_registration as registration_module
    import app.services.order as order_module
    import app.services.certification_final_review as final_review_module

    monkeypatch.setattr(registration_module, "get_db_ctx", db_ctx)
    monkeypatch.setattr(order_module, "get_db_ctx", db_ctx)
    monkeypatch.setattr(final_review_module, "get_db_ctx", db_ctx)
    yield SimpleNamespace(factory=factory, prefix=prefix, db_ctx=db_ctx)

    from app.domain.h3c.src.index import (
        H3cExamBatch,
        H3cMaterial,
        H3cMaterialUpload,
        H3cRefundRequest,
        H3cRegistration,
        H3cReview,
        H3cCorrectionRequest,
        H3cRegistrationVersion,
        H3cExportItem,
        H3cExportJob,
        H3cFinalReview,
    )
    from app.domain.order.src.index import Inventory, InventoryRecord, Order
    from app.domain.plan.src.index import Plan
    from app.domain.user.src.index import AdminUser, User, UserRealname
    from app.domain.user.src.index import AdminSecurityAudit
    from app.domain.certification.src.index import Certification
    from app.models.cert_product import CertProduct

    async with factory() as db:
        batch_ids = select(H3cExamBatch.id).where(
            H3cExamBatch.exam_code.like(f"{prefix}%")
        )
        order_ids = select(Order.id).where(Order.product_type.like(f"{prefix}%"))
        user_ids = select(User.id).where(User.openid.like(f"{prefix}%"))
        registration_ids = select(H3cRegistration.id).where(
            H3cRegistration.user_id.in_(user_ids)
        )
        batches = (
            await db.scalars(
                select(H3cExamBatch).where(H3cExamBatch.exam_code.like(f"{prefix}%"))
            )
        ).all()
        inventory_refs = [f"h3c-batch-{batch.id}" for batch in batches]
        await db.execute(delete(H3cReview).where(H3cReview.registration_id.in_(registration_ids)))
        await db.execute(
            delete(H3cRefundRequest).where(
                H3cRefundRequest.registration_id.in_(registration_ids)
            )
        )
        await db.execute(
            delete(H3cMaterial).where(H3cMaterial.registration_id.in_(registration_ids))
        )
        await db.execute(
            delete(H3cMaterialUpload).where(
                H3cMaterialUpload.storage_key.like(f"h3c/materials/%{prefix}%")
            )
        )
        await db.execute(
            delete(H3cCorrectionRequest).where(
                H3cCorrectionRequest.registration_id.in_(registration_ids)
            )
        )
        await db.execute(
            delete(H3cRegistrationVersion).where(
                H3cRegistrationVersion.registration_id.in_(registration_ids)
            )
        )
        await db.execute(
            delete(H3cFinalReview).where(
                H3cFinalReview.registration_id.in_(registration_ids)
            )
        )
        await db.execute(
            delete(H3cExportItem).where(
                H3cExportItem.registration_id.in_(registration_ids)
            )
        )
        await db.execute(
            delete(H3cExportJob).where(H3cExportJob.batch_id.in_(batch_ids))
        )
        await db.execute(
            delete(H3cRegistration).where(H3cRegistration.id.in_(registration_ids))
        )
        inventory_ids = select(Inventory.id).where(
            Inventory.ref_code.in_(inventory_refs)
        )
        await db.execute(
            delete(InventoryRecord).where(InventoryRecord.inventory_id.in_(
                inventory_ids
            ))
        )
        await db.execute(delete(Order).where(Order.id.in_(order_ids)))
        await db.execute(
            delete(Inventory).where(Inventory.ref_code.in_(inventory_refs))
        )
        await db.execute(delete(H3cExamBatch).where(H3cExamBatch.id.in_(batch_ids)))
        await db.execute(delete(Plan).where(Plan.product_type.like(f"{prefix}%")))
        await db.execute(
            delete(Certification).where(Certification.code.like(f"{prefix}%"))
        )
        await db.execute(delete(CertProduct).where(CertProduct.code.like(f"{prefix}%")))
        await db.execute(delete(UserRealname).where(UserRealname.user_id.in_(user_ids)))
        await db.execute(
            text(
                "ALTER TABLE admin_security_audit "
                "DISABLE TRIGGER trg_admin_security_audit_append_only"
            )
        )
        await db.execute(
            delete(AdminSecurityAudit).where(
                AdminSecurityAudit.actor_admin_id.in_(
                    select(AdminUser.id).where(
                        AdminUser.username.like(f"{prefix}%")
                    )
                )
            )
        )
        await db.execute(
            text(
                "ALTER TABLE admin_security_audit "
                "ENABLE TRIGGER trg_admin_security_audit_append_only"
            )
        )
        await db.execute(
            delete(AdminUser).where(AdminUser.username.like(f"{prefix}%"))
        )
        await db.execute(delete(User).where(User.id.in_(user_ids)))
        await db.commit()
    await engine.dispose()


async def _seed(context, *, product_source="certification"):
    from app.domain.certification.src.index import Certification
    from app.domain.h3c.src.index import H3cExamBatch, H3cMaterialUpload
    from app.domain.order.src.index import Inventory, InventoryRecord
    from app.domain.plan.src.index import Plan
    from app.domain.user.src.index import AdminUser, User, UserRealname

    code = f"{context.prefix}_H3C"
    now = datetime.now(timezone.utc)
    async with context.factory() as db:
        admin = AdminUser(
            username=f"{context.prefix}_admin",
            password_hash="integration-only-hash",
            role="cert_admin",
            must_change_password=False,
        )
        db.add(admin)
        await db.flush()
        user = User(openid=f"{context.prefix}_user", phone="13800000001")
        db.add(user)
        await db.flush()
        db.add(
            UserRealname(
                user_id=user.id,
                user_type="normal",
                real_name="王小明",
                id_card_number="510101200001010123",
                status="verified",
            )
        )
        if product_source == "certification":
            db.add(
                Certification(
                    name=code,
                    chinese_name=code,
                    code=code,
                    vendor="H3C",
                    is_active=True,
                )
            )
        else:
            from app.models.cert_product import CertProduct

            db.add(
                CertProduct(
                    type="h3c",
                    code=code,
                    name=code,
                    chinese_name=code,
                    is_active=True,
                    coupon_price_cents=0,
                    student_price_cents=0,
                    full_price_cents=0,
                )
            )
        plan = Plan(
            product_type=code,
            name=f"{context.prefix} batch",
            apply_start=now - timedelta(hours=1),
            apply_end=now + timedelta(days=7),
            exam_date=now + timedelta(days=30),
            capacity=1,
            price_cents=20000,
            exam_location="成都",
            status="published",
            published_at=now,
        )
        db.add(plan)
        await db.flush()
        batch = H3cExamBatch(
            plan_id=plan.id,
            exam_code=f"{context.prefix}_GB0",
            country="CHN",
            language="CHS",
            identity_tag="内部员工",
            coupon_price_cents=0,
            student_price_cents=10000,
            full_price_cents=20000,
            payment_timeout_minutes=30,
            resubmission_window_hours=72,
            max_resubmissions=2,
            max_material_bytes=1024 * 1024,
        )
        db.add(batch)
        await db.flush()
        inventory = Inventory(
            inventory_type="h3c_batch",
            ref_code=f"h3c-batch-{batch.id}",
            total_quota=1,
            available_quota=1,
            locked_quota=0,
            sold_quota=0,
            is_active=True,
        )
        db.add(inventory)
        await db.flush()
        db.add(
            InventoryRecord(
                inventory_id=inventory.id,
                action="initialize",
                quantity=1,
                before_total_quota=0,
                before_available_quota=0,
                before_locked_quota=0,
                before_sold_quota=0,
                after_total_quota=1,
                after_available_quota=1,
                after_locked_quota=0,
                after_sold_quota=0,
                reason="test_seed",
            )
        )
        material_key = f"h3c/materials/{user.id}/{context.prefix}-coupon.jpg"
        db.add(
            H3cMaterialUpload(
                user_id=user.id,
                material_type="coupon_proof",
                storage_key=material_key,
                original_filename="coupon.jpg",
                size_bytes=128,
                sha256="a" * 64,
            )
        )
        await db.commit()
        return SimpleNamespace(
            admin_id=admin.id,
            user_id=user.id,
            batch_id=batch.id,
            plan_id=plan.id,
            code=code,
            material_key=material_key,
            inventory_id=inventory.id,
        )


def _request(context, seed, *, registration_type="coupon"):
    from app.schemas.h3c_registration import H3cOrderCreate

    return H3cOrderCreate(
        batch_id=seed.batch_id,
        registration_type=registration_type,
        candidate_name="王小明",
        gender="男",
        candidate_idcard="510101200001010123",
        school="智天远",
        address="成都市",
        phone="13800000001",
        email="user@example.com",
        education="本科",
        first_name_en="Xiaoming",
        last_name_en="Wang",
        coupon_code="COUPON-001" if registration_type == "coupon" else None,
        verify_code=None,
        coupon_proof_key=seed.material_key if registration_type == "coupon" else None,
        student_proof_key=None,
    )


async def test_h3c_zero_price_review_and_resubmission_refund_flow(context):
    from app.port.exceptions import ConflictException, NotFoundException
    from app.services.h3c_registration import H3cRegistrationService

    seed = await _seed(context)
    service = H3cRegistrationService()
    created = await service.create_order(seed.user_id, _request(context, seed))
    assert all(row.exam_location is None for row in await service.list_user_batches())

    assert created.status == "pending_review"
    assert created.order_status == "completed"
    assert created.price_cents == 0
    assert created.registration_no == f"H3C-COUPON-{created.id:08d}"
    assert [item.material_type for item in created.materials] == ["coupon_proof"]
    assert created.candidate_snapshot["birth_date"] == "2000/01/01"

    with pytest.raises(ConflictException, match="该身份证号已报名此考试批次"):
        await service.create_order(seed.user_id, _request(context, seed))

    rejected = await service.review(
        admin_id=seed.admin_id,
        registration_id=created.id,
        decision_data={
            "decision": "rejected",
            "reason_code": "image_unclear",
            "reason_detail": "图片模糊",
            "rejected_material_types": ["coupon_proof"],
        },
    )
    assert rejected.status == "rejected_awaiting_resubmission"
    assert rejected.resubmission_due_at is not None

    from app.domain.h3c.src.index import H3cMaterialUpload

    replacement_key = f"h3c/materials/{seed.user_id}/{context.prefix}-replacement.jpg"
    async with context.factory() as db:
        db.add(
            H3cMaterialUpload(
                user_id=seed.user_id,
                material_type="coupon_proof",
                storage_key=replacement_key,
                original_filename="replacement.jpg",
                size_bytes=256,
                sha256="b" * 64,
            )
        )
        await db.commit()
    resubmitted = await service.resubmit_materials(
        seed.user_id,
        created.id,
        {"coupon_proof_key": replacement_key, "student_proof_key": None},
    )
    assert resubmitted.status == "pending_review"
    assert resubmitted.resubmission_count == 1
    assert len(resubmitted.materials) == 2
    assert [item.is_current for item in resubmitted.materials] == [False, True]

    second_reject = await service.review(
        admin_id=seed.admin_id,
        registration_id=created.id,
        decision_data={
            "decision": "rejected",
            "reason_code": "suspected_forged_material",
            "reason_detail": "材料存疑",
            "rejected_material_types": ["coupon_proof"],
        },
    )
    assert second_reject.status == "rejected_awaiting_resubmission"

    second_replacement_key = f"h3c/materials/{seed.user_id}/{context.prefix}-replacement-2.jpg"
    async with context.factory() as db:
        db.add(
            H3cMaterialUpload(
                user_id=seed.user_id,
                material_type="coupon_proof",
                storage_key=second_replacement_key,
                original_filename="replacement-2.jpg",
                size_bytes=256,
                sha256="c" * 64,
            )
        )
        await db.commit()
    second_resubmission = await service.resubmit_materials(
        seed.user_id,
        created.id,
        {"coupon_proof_key": second_replacement_key, "student_proof_key": None},
    )
    assert second_resubmission.status == "pending_review"
    assert second_resubmission.resubmission_count == 2

    final_reject = await service.review(
        admin_id=seed.admin_id,
        registration_id=created.id,
        decision_data={
            "decision": "rejected",
            "reason_code": "suspected_forged_material",
            "reason_detail": "第二次补交后仍存疑",
            "rejected_material_types": ["coupon_proof"],
        },
    )
    assert final_reject.status == "pending_refund_confirmation"

    from app.domain.h3c.src.index import H3cRefundRequest

    async with context.factory() as db:
        refund = await db.scalar(
            select(H3cRefundRequest).where(
                H3cRefundRequest.registration_id == created.id
            )
        )
        assert refund is not None
    assert refund.request_kind == "review_failed"
    assert refund.amount_cents == 0


async def test_h3c_rejects_proxy_registration_and_freezes_verified_identity(context):
    from app.domain.order.src.index import Order
    from app.domain.user.src.index import User
    from app.port.exceptions import BusinessException, ConflictException
    from app.services.h3c_registration import H3cRegistrationService

    seed = await _seed(context)
    service = H3cRegistrationService()
    proxy_request = _request(context, seed).model_copy(
        update={"candidate_name": "代报名"}
    )
    with pytest.raises(ConflictException, match="本人不一致"):
        await service.create_order(seed.user_id, proxy_request)

    async with context.factory() as db:
        unverified = User(openid=f"{context.prefix}_unverified")
        db.add(unverified)
        await db.commit()
        unverified_id = unverified.id

    with pytest.raises(BusinessException, match="请先完成实名认证"):
        await service.create_order(unverified_id, _request(context, seed))

    created = await service.create_order(seed.user_id, _request(context, seed))
    identity_basis = created.candidate_snapshot["identity_verification"]
    assert created.candidate_snapshot["candidate_name"] == "王小明"
    assert created.candidate_snapshot["candidate_idcard"] == "510101200001010123"
    assert identity_basis["source_table"] == "user_realname"
    assert identity_basis["status"] == "verified"
    assert identity_basis["real_name"] == "王小明"
    assert identity_basis["id_card_number"] == "510101200001010123"

    async with context.factory() as db:
        order_count = len(
            (
                await db.execute(
                    select(Order).where(Order.user_id.in_([seed.user_id, unverified_id]))
                )
            ).scalars().all()
        )
    assert order_count == 1


async def test_generic_order_creation_rejects_h3c(context):
    from app.domain.order.src.index import Order
    from app.port.exceptions import DedicatedCertificationOrderRequiredException
    from app.schemas.order import OrderCreate
    from app.services.order import OrderService

    seed = await _seed(context)
    payload = OrderCreate(
        order_kind="certification",
        product_type=seed.code,
        candidate_name="王小明",
        candidate_phone="13800000001",
    )
    with pytest.raises(
        DedicatedCertificationOrderRequiredException, match="H3C"
    ) as exc_info:
        await OrderService().create_order(seed.user_id, payload)

    assert exc_info.value.code == 40210
    assert exc_info.value.detail == {
        "reason": "dedicated_certification_order_required",
        "vendor": "H3C",
    }
    async with context.factory() as db:
        orders = (
            await db.execute(select(Order).where(Order.user_id == seed.user_id))
        ).scalars().all()
    assert orders == []


async def test_h3c_correction_versions_and_return_after_approval(context):
    from app.domain.h3c.src.index import (
        H3cCorrectionRequest,
        H3cRegistrationVersion,
    )
    from app.schemas.h3c_registration import H3cResubmissionCreate
    from app.services.h3c_registration import H3cRegistrationService

    seed = await _seed(context)
    service = H3cRegistrationService()
    created = await service.create_order(seed.user_id, _request(context, seed))
    approved = await service.review(
        admin_id=seed.admin_id,
        registration_id=created.id,
        decision_data={"decision": "approved"},
    )
    assert approved.status == "approved"

    returned = await service.review(
        admin_id=seed.admin_id,
        registration_id=created.id,
        decision_data={
            "decision": "rejected",
            "reason_code": "verify_code_invalid",
            "reason_detail": "邮箱需要补正",
            "allowed_fields": ["email"],
        },
    )
    assert returned.status == "rejected_awaiting_resubmission"
    assert set(returned.pending_correction.allowed_fields) == {"email"}

    corrected = await service.resubmit_materials(
        seed.user_id,
        created.id,
        H3cResubmissionCreate(email="corrected@example.com"),
    )
    assert corrected.status == "pending_review"
    assert corrected.candidate_snapshot["email"] == "corrected@example.com"

    async with context.factory() as db:
        versions = (
            await db.scalars(
                select(H3cRegistrationVersion).where(
                    H3cRegistrationVersion.registration_id == created.id
                ).order_by(H3cRegistrationVersion.version_no)
            )
        ).all()
        correction = await db.scalar(
            select(H3cCorrectionRequest).where(
                H3cCorrectionRequest.registration_id == created.id
            )
        )
    assert [row.version_no for row in versions] == [1, 2]
    assert [row.is_current for row in versions] == [False, True]
    assert versions[0].candidate_snapshot["email"] == "user@example.com"
    assert correction.status == "submitted"


async def test_h3c_direct_reject_refund_authorizes_worker(context):
    from app.domain.h3c.src.index import H3cRefundRequest
    from app.schemas.h3c_registration import H3cRejectRefundRequest
    from app.services.h3c_registration import H3cRegistrationService

    seed = await _seed(context)
    service = H3cRegistrationService()
    created = await service.create_order(seed.user_id, _request(context, seed))
    rejected = await service.reject_and_refund(
        admin_id=seed.admin_id,
        registration_id=created.id,
        data=H3cRejectRefundRequest(
            reason_code="review_rejected",
            reason_detail="资料不符合报名要求",
        ),
    )
    assert rejected.status == "refund_processing"
    async with context.factory() as db:
        refund = await db.scalar(
            select(H3cRefundRequest).where(
                H3cRefundRequest.registration_id == created.id
            )
        )
    assert refund.status == "approved"
    assert refund.approved_by_admin_id == seed.admin_id
    assert refund.out_refund_no == f"H3RF{refund.id:028d}"


async def test_h3c_reject_without_refund_approval_waits_for_payment_review(context):
    from app.domain.h3c.src.index import H3cRefundRequest
    from app.schemas.h3c_registration import H3cRejectRefundRequest
    from app.services.h3c_registration import H3cRegistrationService

    seed = await _seed(context)
    created = await H3cRegistrationService().create_order(
        seed.user_id, _request(context, seed)
    )
    rejected = await H3cRegistrationService().reject_and_refund(
        admin_id=seed.admin_id,
        registration_id=created.id,
        data=H3cRejectRefundRequest(
            reason_code="review_rejected",
            reason_detail="资料不符合报名要求",
        ),
        approve_refund=False,
    )
    assert rejected.status == "pending_refund_confirmation"
    async with context.factory() as db:
        refund = await db.scalar(
            select(H3cRefundRequest).where(
                H3cRefundRequest.registration_id == created.id
            )
        )
    assert refund.status == "requested"
    assert refund.approved_by_admin_id is None
    assert refund.out_refund_no is None


async def test_h3c_refund_reject_restores_correction_window(context, monkeypatch):
    from app.domain.h3c.src.index import (
        H3cCorrectionRequest,
        H3cRefundRequest,
        H3cRegistration,
        H3cReview,
    )
    from app.domain.user.src.index import AdminSecurityAudit
    from app.schemas.h3c_registration import H3cRejectRefundRequest
    from app.services import h3c_refund as refund_module
    from app.services.h3c_registration import H3cRegistrationService

    monkeypatch.setattr(refund_module, "get_db_ctx", context.db_ctx)
    seed = await _seed(context)
    created = await H3cRegistrationService().create_order(
        seed.user_id, _request(context, seed)
    )
    await H3cRegistrationService().reject_and_refund(
        admin_id=seed.admin_id,
        registration_id=created.id,
        data=H3cRejectRefundRequest(
            reason_code="review_rejected",
            reason_detail="资料不符合报名要求",
        ),
        approve_refund=False,
    )
    async with context.factory() as db:
        refund = await db.scalar(
            select(H3cRefundRequest).where(
                H3cRefundRequest.registration_id == created.id
            )
        )
        registration = await db.get(H3cRegistration, created.id)
        assert refund is not None
        assert registration is not None
        registration.resubmission_count = 2
        await db.commit()
        refund_id = refund.id

    rejected = await refund_module.H3cRefundService().reject(
        admin_id=seed.admin_id,
        refund_id=refund_id,
        reason="银行凭证与订单不一致",
    )
    assert rejected.status == "rejected"
    assert rejected.decided_scope == "payment"
    assert rejected.rejection_reason == "银行凭证与订单不一致"

    async with context.factory() as db:
        refund = await db.get(H3cRefundRequest, refund_id)
        registration = await db.get(H3cRegistration, created.id)
        review = await db.scalar(
            select(H3cReview)
            .where(H3cReview.registration_id == created.id)
            .order_by(H3cReview.id.desc())
            .limit(1)
        )
        correction = await db.scalar(
            select(H3cCorrectionRequest).where(
                H3cCorrectionRequest.registration_id == created.id,
                H3cCorrectionRequest.status == "pending",
            )
        )
        audit = await db.scalar(
            select(AdminSecurityAudit)
            .where(AdminSecurityAudit.action == "refund.rejected")
            .order_by(AdminSecurityAudit.id.desc())
            .limit(1)
        )
    assert refund is not None and refund.status == "rejected"
    assert refund.requested_scope == "info"
    assert review is not None and review.review_scope == "info"
    assert registration is not None
    assert registration.status == "rejected_awaiting_resubmission"
    assert registration.resubmission_due_at is not None
    assert registration.close_reason is None
    assert correction is not None
    assert audit is not None
    assert audit.summary["review_scope"] == "payment"
    assert audit.summary["refund_id"] == refund_id
    assert audit.summary["resubmission_count_before"] == 2
    assert audit.summary["resubmission_count_after"] == 1
    assert audit.summary["extra_resubmission_granted"] is True
    assert audit.summary["from_status"] == "pending_refund_confirmation"
    assert audit.summary["to_status"] == "rejected_awaiting_resubmission"


async def test_h3c_refund_reject_rejects_non_pending_refund(context, monkeypatch):
    from app.domain.h3c.src.index import H3cRefundRequest
    from app.port.exceptions import ConflictException
    from app.services import h3c_refund as refund_module

    monkeypatch.setattr(refund_module, "get_db_ctx", context.db_ctx)
    seed = await _seed(context)
    from app.schemas.h3c_registration import H3cRejectRefundRequest
    from app.services.h3c_registration import H3cRegistrationService

    created = await H3cRegistrationService().create_order(
        seed.user_id, _request(context, seed)
    )
    await H3cRegistrationService().reject_and_refund(
        admin_id=seed.admin_id,
        registration_id=created.id,
        data=H3cRejectRefundRequest(
            reason_code="review_rejected",
            reason_detail="资料不符合报名要求",
        ),
        approve_refund=True,
    )
    async with context.factory() as db:
        refund = await db.scalar(
            select(H3cRefundRequest).where(
                H3cRefundRequest.registration_id == created.id
            )
        )
        assert refund is not None
        refund_id = refund.id
    with pytest.raises(ConflictException):
        await refund_module.H3cRefundService().reject(
            admin_id=seed.admin_id,
            refund_id=refund_id,
            reason="不应允许",
        )


async def test_h3c_refund_reject_cannot_revive_closed_states(context, monkeypatch):
    from app.domain.h3c.src.index import H3cRefundRequest, H3cRegistration
    from app.domain.order.src.index import Order
    from app.port.exceptions import ConflictException
    from app.schemas.h3c_registration import H3cRejectRefundRequest
    from app.services import h3c_refund as refund_module
    from app.services.h3c_registration import H3cRegistrationService

    monkeypatch.setattr(refund_module, "get_db_ctx", context.db_ctx)
    seed = await _seed(context)
    created = await H3cRegistrationService().create_order(
        seed.user_id, _request(context, seed)
    )
    await H3cRegistrationService().reject_and_refund(
        admin_id=seed.admin_id,
        registration_id=created.id,
        data=H3cRejectRefundRequest(
            reason_code="review_rejected",
            reason_detail="资料不符合报名要求",
        ),
        approve_refund=False,
    )
    async with context.factory() as db:
        refund = await db.scalar(
            select(H3cRefundRequest).where(
                H3cRefundRequest.registration_id == created.id
            )
        )
        registration = await db.get(H3cRegistration, created.id)
        order = await db.get(Order, created.order_id)
        assert refund is not None and registration is not None and order is not None
        refund_id = refund.id

        registration.status = "refunded_closed"
        await db.commit()
        with pytest.raises(ConflictException, match="报名当前状态"):
            await refund_module.H3cRefundService().reject(
                admin_id=seed.admin_id,
                refund_id=refund_id,
                reason="不应复活已退款报名",
            )

        registration.status = "pending_refund_confirmation"
        order.status = "refunded"
        await db.commit()
        with pytest.raises(ConflictException, match="订单已退款或关闭"):
            await refund_module.H3cRefundService().reject(
                admin_id=seed.admin_id,
                refund_id=refund_id,
                reason="不应复活已退款订单",
            )

    async with context.factory() as db:
        refund = await db.get(H3cRefundRequest, refund_id)
        registration = await db.get(H3cRegistration, created.id)
    assert refund is not None and refund.status == "requested"
    assert registration is not None and registration.status == "pending_refund_confirmation"


async def test_h3c_refund_reject_blocks_inconsistent_user_chain(context, monkeypatch):
    from app.domain.h3c.src.index import H3cRefundRequest, H3cRegistration
    from app.domain.user.src.index import AdminSecurityAudit, User
    from app.port.exceptions import ConflictException
    from app.schemas.h3c_registration import H3cRejectRefundRequest
    from app.services import h3c_refund as refund_module
    from app.services.h3c_registration import H3cRegistrationService

    monkeypatch.setattr(refund_module, "get_db_ctx", context.db_ctx)
    seed = await _seed(context)
    created = await H3cRegistrationService().create_order(
        seed.user_id, _request(context, seed)
    )
    await H3cRegistrationService().reject_and_refund(
        admin_id=seed.admin_id,
        registration_id=created.id,
        data=H3cRejectRefundRequest(
            reason_code="review_rejected",
            reason_detail="资料不符合报名要求",
        ),
        approve_refund=False,
    )
    async with context.factory() as db:
        refund = await db.scalar(
            select(H3cRefundRequest).where(
                H3cRefundRequest.registration_id == created.id
            )
        )
        assert refund is not None
        refund_id = refund.id
        other_user = User(openid=f"{context.prefix}_other")
        db.add(other_user)
        await db.flush()
        refund.user_id = other_user.id
        await db.commit()
        audits_before = len(
            (
                await db.scalars(
                    select(AdminSecurityAudit).where(
                        AdminSecurityAudit.actor_admin_id == seed.admin_id,
                        AdminSecurityAudit.action == "refund.rejected",
                    )
                )
            ).all()
        )

    with pytest.raises(ConflictException, match="关联不一致"):
        await refund_module.H3cRefundService().reject(
            admin_id=seed.admin_id,
            refund_id=refund_id,
            reason="链路不一致不得驳回",
        )

    async with context.factory() as db:
        refund = await db.get(H3cRefundRequest, refund_id)
        registration = await db.get(H3cRegistration, created.id)
        audits_after = len(
            (
                await db.scalars(
                    select(AdminSecurityAudit).where(
                        AdminSecurityAudit.actor_admin_id == seed.admin_id,
                        AdminSecurityAudit.action == "refund.rejected",
                    )
                )
            ).all()
        )
    assert refund is not None and refund.status == "requested"
    assert registration is not None and registration.status == "pending_refund_confirmation"
    assert audits_after == audits_before


async def test_h3c_order_accepts_cert_product_only_batch(context):
    """批次编码仅存在于认证产品（cert_product）时，报名不再被旧表校验拦截。"""
    from app.services.h3c_registration import H3cRegistrationService

    seed = await _seed(context, product_source="cert_product")
    created = await H3cRegistrationService().create_order(
        seed.user_id,
        _request(context, seed),
    )

    assert created.status == "pending_review"
    assert created.order_status == "completed"


async def test_h3c_notice_snapshot_accepts_the_last_available_seat(context, monkeypatch):
    from app.services.h3c_registration import H3cRegistrationService
    from app.services.certification_journey import CertificationJourneyService, user_journey
    from app.domain.h3c.src.index import H3cRegistrationVersion
    seed = await _seed(context, product_source="cert_product")
    monkeypatch.setattr("app.services.certification_journey.get_db_ctx", context.db_ctx)
    notice = await CertificationJourneyService().notice("h3c", seed.batch_id, "coupon")
    request = _request(context, seed).model_copy(update={"notice_hash": notice["notice_hash"]})
    created = await H3cRegistrationService().create_order(seed.user_id, request)
    assert created.candidate_snapshot["enrollment_notice"]["price"]["price_cents"] == 0
    async with context.factory() as db:
        version = await db.scalar(select(H3cRegistrationVersion).where(H3cRegistrationVersion.registration_id == created.id))
        assert version.candidate_snapshot["enrollment_notice"]["notice_hash"] == notice["notice_hash"]
    journey = await user_journey("h3c", created.id, seed.user_id)
    assert journey["progress"]["stage"] == 2


async def test_h3c_final_review_requires_effective_export_version(context):
    from app.domain.h3c.src.index import (
        H3cExportItem,
        H3cExportJob,
        H3cFinalReview,
        H3cRegistrationVersion,
    )
    from app.port.exceptions import ConflictException, NotFoundException
    from app.schemas.h3c_registration import H3cFinalReviewRequest
    from app.services.certification_final_review import H3cFinalReviewService
    from app.services.h3c_registration import H3cRegistrationService

    seed = await _seed(context)
    service = H3cRegistrationService()
    created = await service.create_order(seed.user_id, _request(context, seed))
    await service.review(
        admin_id=seed.admin_id,
        registration_id=created.id,
        decision_data={"decision": "approved"},
    )
    final_service = H3cFinalReviewService()
    with pytest.raises(NotFoundException, match="导出版本"):
        await final_service.review(
            admin_id=seed.admin_id,
            registration_id=created.id,
            data=H3cFinalReviewRequest(export_item_id=999999),
        )

    async with context.factory() as db:
        version = await db.scalar(
            select(H3cRegistrationVersion).where(
                H3cRegistrationVersion.registration_id == created.id,
                H3cRegistrationVersion.is_current.is_(True),
            )
        )
        job = H3cExportJob(
            batch_id=seed.batch_id,
            registration_type="coupon",
            artifact_type="embedded_xlsx",
            requested_by_admin_id=seed.admin_id,
            include_statuses=["approved"],
            status="succeeded",
            registration_count=1,
            storage_key="test-export.xlsx",
        )
        db.add(job)
        await db.flush()
        item = H3cExportItem(
            job_id=job.id,
            registration_id=created.id,
            registration_version_id=version.id,
            candidate_snapshot=version.candidate_snapshot,
            material_versions=version.material_versions,
            is_valid=True,
        )
        db.add(item)
        await db.commit()
        item_id = item.id

    finalized = await final_service.review(
        admin_id=seed.admin_id,
        registration_id=created.id,
        data=H3cFinalReviewRequest(export_item_id=item_id),
    )
    assert finalized.status == "final_approved"
    async with context.factory() as db:
        review = await db.scalar(
            select(H3cFinalReview).where(H3cFinalReview.registration_id == created.id)
        )
    assert review.decision == "approved"
    assert review.export_item_id == item_id

    with pytest.raises(ConflictException, match="仅初审通过"):
        await final_service.review(
            admin_id=seed.admin_id,
            registration_id=created.id,
            data=H3cFinalReviewRequest(export_item_id=item_id),
        )


async def test_inactive_product_cannot_return_through_legacy_or_public_batches(context, monkeypatch):
    from app.domain.user.src.index import User, UserRealname
    import app.services.certification as certification_module
    from app.domain.certification.src.index import Certification
    from app.models.cert_product import CertProduct
    from app.schemas.certification import CertificationFilter
    from app.port.exceptions import BusinessException, NotFoundException
    from app.services.certification import CertificationService
    from app.services.h3c_registration import H3cRegistrationService

    monkeypatch.setattr(certification_module, "get_db_ctx", context.db_ctx)
    seed = await _seed(context, product_source="cert_product")
    service = H3cRegistrationService()
    created = await service.create_order(seed.user_id, _request(context, seed))
    async with context.factory() as db:
        product = await db.scalar(select(CertProduct).where(CertProduct.code == seed.code))
        product.is_active = False
        legacy = Certification(id=product.id+100000, name=seed.code, chinese_name=seed.code, code=seed.code, vendor="H3C", is_active=True)
        db.add(legacy)
        await db.commit()
        product_id, legacy_id = product.id, legacy.id
    catalog = CertificationService()
    for filters in [None, CertificationFilter(vendor="H3C")]:
        assert seed.code not in {row.code for row in await catalog.list_certifications(filters)}
    assert seed.batch_id not in {row.id for row in await service.list_user_batches()}
    with pytest.raises(NotFoundException): await catalog.get_detail(product_id)
    with pytest.raises(NotFoundException): await catalog.get_detail(legacy_id)
    async with context.factory() as db:
        second_user = User(openid=f"{context.prefix}_second", phone="13800000002")
        db.add(second_user); await db.flush()
        db.add(UserRealname(user_id=second_user.id, user_type="normal", real_name="另一人",
                            id_card_number="510101200001010124", status="verified"))
        await db.commit()
    with pytest.raises(BusinessException, match="已下架"):
        await service.create_order(second_user.id, _request(context, seed).model_copy(update={
            "candidate_name":"另一人", "candidate_idcard":"510101200001010124",
        }))
    detail = await service.get_registration(seed.user_id, created.id)
    assert detail.id == created.id
    assert detail.exam_location is None
    # Managed vendors never fall back to enabled legacy-only products.
    async with context.factory() as db:
        fallback = Certification(
            id=product_id + 200000,
            name=seed.code + "old",
            chinese_name="旧产品",
            code=seed.code + "old",
            vendor="H3C",
            is_active=True,
        )
        db.add(fallback); await db.commit()
        fallback_id = fallback.id
    assert seed.code+"old" not in {row.code for row in await catalog.list_certifications()}
    with pytest.raises(NotFoundException):
        await catalog.get_detail(fallback_id)
    async with context.factory() as db:
        product = await db.get(CertProduct, product_id)
        product.is_active = True
        await db.commit()
    public_detail = await catalog.get_detail(product_id)
    assert public_detail.is_active and public_detail.created_at and public_detail.updated_at
    assert (await catalog.get_detail(legacy_id)).id == product_id
    assert [row.code for row in await catalog.list_certifications()].count(seed.code) == 1


@pytest.mark.parametrize("initial_method", ["online_code", "stamped_certificate"])
async def test_student_method_corrections_are_atomic_and_versioned(context, initial_method):
    from app.domain.h3c.src.index import H3cExamBatch, H3cMaterialUpload
    from app.schemas.h3c_registration import H3cOrderCreate
    from app.services.h3c_registration import H3cRegistrationService
    from app.port.exceptions import ValidationException

    seed = await _seed(context, product_source="cert_product")
    original_key = f"h3c/materials/{seed.user_id}/{context.prefix}-student-original.jpg"
    replacement_key = f"h3c/materials/{seed.user_id}/{context.prefix}-student-new.jpg"
    async with context.factory() as db:
        batch = await db.get(H3cExamBatch, seed.batch_id)
        batch.student_price_cents = 0
        for key, digest in [(original_key, "a"), (replacement_key, "b")]:
            db.add(H3cMaterialUpload(user_id=seed.user_id, material_type="student_proof", storage_key=key,
                                    original_filename="student.jpg", size_bytes=128, sha256=digest*64))
        await db.commit()
    values = _request(context, seed).model_dump()
    values.update(registration_type="student", coupon_code=None, coupon_proof_key=None,
                  student_verification_method=initial_method,
                  verify_code="CODE" if initial_method == "online_code" else None, student_proof_key=original_key)
    service = H3cRegistrationService()
    created = await service.create_order(seed.user_id, H3cOrderCreate(**values))
    assert created.candidate_snapshot["student_verification_method"] == initial_method
    returned = await service.review(admin_id=seed.admin_id, registration_id=created.id, decision_data={
        "decision":"rejected", "reason_code":"material_type_mismatch", "rejected_material_types":["student_proof"],
    })
    assert set(returned.pending_correction.allowed_fields) == {"student_verification_method", "verify_code"}
    target = "stamped_certificate" if initial_method == "online_code" else "online_code"
    changes = {"student_verification_method":target, "verify_code":None if target == "stamped_certificate" else "NEW-CODE", "student_proof_key":replacement_key}
    for invalid in [
        {key:value for key,value in changes.items() if key != "verify_code"},
        {key:value for key,value in changes.items() if key != "student_proof_key"},
        {**changes, "student_proof_key":original_key},
    ]:
        with pytest.raises(ValidationException): await service.resubmit_materials(seed.user_id, created.id, invalid)
        unchanged = await service.get_registration(seed.user_id, created.id)
        assert unchanged.status == "rejected_awaiting_resubmission"
        assert unchanged.candidate_snapshot["student_verification_method"] == initial_method
    updated = await service.resubmit_materials(seed.user_id, created.id, changes)
    assert updated.status == "pending_review"
    assert updated.order_id == created.order_id
    assert updated.candidate_snapshot["verify_code"] == changes["verify_code"]
    assert updated.candidate_snapshot["student_verification_method"] == target
    assert len(updated.versions) == 2
    assert next(version for version in updated.versions if version.version_no == 1).candidate_snapshot["student_verification_method"] == initial_method
    assert {row.sha256 for row in updated.materials if row.is_current} == {"b"*64}
