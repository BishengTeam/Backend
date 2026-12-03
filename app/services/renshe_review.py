from app.services.renshe_review_requirements import resolve_requirements, checklist_snapshot, version_configuration
from app.services.registration_payment_guard import payment_summary, require_review_payment
from datetime import datetime, timezone

from sqlalchemy import String, cast, func, or_, select

from app.adapter.database import get_db_ctx
from app.domain.order.src.index import Order
from app.domain.plan.src.index import Plan
from app.domain.renshe.src.index import (
    assert_application_transition,
    RensheApplication,
    RensheApplicationVersion,
    RensheAuditLog,
    RensheExportItem,
    RensheExportJob,
    RensheMaterial,
    RensheReview,
    RensheReviewCorrection,
    RensheRefundRequest,
)
from app.domain.user.src.index import UserRealname
from app.port.exceptions import (
    BusinessException,
    ConflictException,
    NotFoundException,
    ValidationException,
)
from app.schemas.common import PaginatedData
from app.schemas.renshe import (
    RensheAdminApplicationDetailResponse,
    RensheAdminApplicationListItem,
    RensheAdminVersionDetailResponse,
    RensheApplicationResponse,
    RensheApplicationPlanSummary,
    RensheBatchExternalReviewRequest,
    RensheBatchExternalReviewResult,
    RensheMaterialMetadataResponse,
    RensheReviewCorrectionCreate,
    RensheReviewCorrectionResponse,
    RensheReviewCreate,
    RensheReviewResponse,
)
from app.services.renshe_audit import record_best_effort_audit


class RensheReviewService:
    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    async def list_applications(
        self,
        *,
        plan_id: int | None,
        status: str | None,
        page: int,
        page_size: int,
        payment_status: str | None = None,
        payment_state: str | None = None,
        keyword: str | None = None,
        submitted_at_start: datetime | None = None,
        submitted_at_end: datetime | None = None,
    ) -> PaginatedData[RensheAdminApplicationListItem]:
        async with get_db_ctx() as db:
            latest_order_id = (
                select(Order.id)
                .where(Order.application_id == RensheApplication.id)
                .order_by(Order.id.desc())
                .limit(1)
                .correlate(RensheApplication)
                .scalar_subquery()
            )
            base = (
                select(
                    RensheApplication,
                    RensheApplicationVersion,
                    Order,
                    UserRealname,
                )
                .outerjoin(
                    RensheApplicationVersion,
                    RensheApplicationVersion.id == RensheApplication.current_version_id,
                )
                .outerjoin(Order, Order.id == latest_order_id)
                .outerjoin(UserRealname, UserRealname.user_id == RensheApplication.user_id)
            )
            if plan_id is not None:
                base = base.where(RensheApplication.plan_id == plan_id)
            if status is not None:
                base = base.where(RensheApplication.status == status)
            if payment_state:
                from app.services.registration_payment_guard import payment_filter
                base = base.where(payment_filter(payment_state))
            if payment_status is not None:
                if payment_status not in {"pending", "paid", "completed", "refunded", "closed"}:
                    raise ConflictException("不支持的订单状态筛选")
                base = base.where(Order.status == payment_status)
            if submitted_at_start is not None:
                base = base.where(RensheApplication.submitted_at >= submitted_at_start)
            if submitted_at_end is not None:
                base = base.where(RensheApplication.submitted_at <= submitted_at_end)
            if keyword and keyword.strip():
                term = f"%{keyword.strip()}%"
                base = base.where(
                    or_(
                        cast(RensheApplication.id, String).ilike(term),
                        RensheApplicationVersion.realname_snapshot["real_name"]
                        .as_string()
                        .ilike(term),
                        RensheApplicationVersion.realname_snapshot["id_card_number"]
                        .as_string()
                        .ilike(term),
                        RensheApplicationVersion.form_data["contact_phone"]
                        .as_string()
                        .ilike(term),
                        (
                            RensheApplication.current_version_id.is_(None)
                            & UserRealname.real_name.ilike(term)
                        ),
                        (
                            RensheApplication.current_version_id.is_(None)
                            & UserRealname.id_card_number.ilike(term)
                        ),
                        (
                            RensheApplication.current_version_id.is_(None)
                            & RensheApplication.draft_data["contact_phone"]
                            .as_string()
                            .ilike(term)
                        ),
                    )
                )
            total = await db.scalar(select(func.count()).select_from(base.subquery())) or 0
            rows = (
                await db.execute(
                    base.order_by(RensheApplication.id.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            ).all()
            export_rows = await self._successful_export_rows(
                db, [application.id for application, *_ in rows]
            )
            items = []
            for application, version, order, realname in rows:
                realname_snapshot = dict(version.realname_snapshot) if version else {}
                form_data = dict(version.form_data) if version else dict(application.draft_data or {})
                id_card = realname_snapshot.get("id_card_number")
                candidate_name = realname_snapshot.get("real_name")
                if version is None and realname is not None:
                    id_card = realname.id_card_number
                    candidate_name = realname.real_name
                phone = form_data.get("contact_phone")
                export_snapshot = export_rows.get(application.id)
                items.append(
                    RensheAdminApplicationListItem(
                        id=application.id,
                        plan_id=application.plan_id,
                        user_id=application.user_id,
                        current_version_id=application.current_version_id,
                        status=application.status,
                        candidate_name=candidate_name,
                        id_card_masked=self._mask_id_card(id_card),
                        contact_phone_masked=self._mask_phone(phone),
                        payment_order_id=order.id if order else None,
                        payment_status=order.status if order else None,
                        payment_summary=await payment_summary(db, order, application),
                        submitted_at=application.submitted_at,
                        frozen_at=application.frozen_at,
                        created_at=application.created_at,
                        updated_at=application.updated_at,
                        latest_export_job_id=export_snapshot["job_id"] if export_snapshot else None,
                        latest_export_generation_no=(
                            export_snapshot["generation_no"] if export_snapshot else None
                        ),
                        latest_export_finished_at=(
                            export_snapshot["finished_at"] if export_snapshot else None
                        ),
                        current_version_exported=(
                            export_snapshot["version_id"] == application.current_version_id
                            if export_snapshot
                            else False
                        ),
                    )
                )
            return PaginatedData[RensheAdminApplicationListItem](
                items=items,
                total=total,
                page=page,
                page_size=page_size,
            )

    @staticmethod
    def _mask_id_card(value: str | None) -> str | None:
        if not value or len(value) < 8:
            return value
        return f"{value[:4]}**********{value[-4:]}"

    @staticmethod
    def _mask_phone(value: str | None) -> str | None:
        if not value or len(value) < 7:
            return value
        return f"{value[:3]}****{value[-4:]}"

    async def get_application(
        self, application_id: int, *, actor_id: int | None = None
    ) -> RensheAdminApplicationDetailResponse:
        async with get_db_ctx() as db:
            application = await db.get(RensheApplication, application_id)
            if application is None:
                raise NotFoundException("人社报名")
            versions = (
                await db.execute(
                    select(RensheApplicationVersion)
                    .where(RensheApplicationVersion.application_id == application_id)
                    .order_by(RensheApplicationVersion.version_no.desc())
                )
            ).scalars().all()
            version_ids = [version.id for version in versions]
            materials = []
            reviews = []
            if version_ids:
                materials = (
                    await db.execute(
                        select(RensheMaterial)
                        .where(RensheMaterial.version_id.in_(version_ids))
                        .order_by(RensheMaterial.version_id, RensheMaterial.kind)
                    )
                ).scalars().all()
                reviews = (
                    await db.execute(
                        select(RensheReview)
                        .where(RensheReview.version_id.in_(version_ids))
                        .order_by(RensheReview.reviewed_at, RensheReview.id)
                    )
                ).scalars().all()
            materials_by_version: dict[int, list[RensheMaterial]] = {}
            reviews_by_version: dict[int, list[RensheReview]] = {}
            for material in materials:
                materials_by_version.setdefault(material.version_id, []).append(material)
            for review in reviews:
                reviews_by_version.setdefault(review.version_id, []).append(review)
            order = await db.scalar(
                select(Order)
                .where(Order.application_id == application_id)
                .order_by(Order.id.desc())
                .limit(1)
            )
            refund = await db.scalar(
                select(RensheRefundRequest)
                .where(RensheRefundRequest.application_id == application_id)
                .order_by(RensheRefundRequest.id.desc())
                .limit(1)
            )
            plan = await db.get(Plan, application.plan_id)
            requirements_by_version = {version.id: await resolve_requirements(db, plan, version, materials_by_version.get(version.id, [])) for version in versions}
            payload = RensheAdminApplicationDetailResponse(
                **RensheApplicationResponse.model_validate(application).model_dump(),
                plan=RensheApplicationPlanSummary.model_validate(plan),
                versions=[
                    RensheAdminVersionDetailResponse(
                        project_config_id=version.project_config_id,
                        review_requirements=requirements_by_version[version.id],
                        id=version.id,
                        version_no=version.version_no,
                        submitted_at=version.submitted_at,
                        realname_snapshot=dict(version.realname_snapshot),
                        student_snapshot=dict(version.student_snapshot),
                        form_data=dict(version.form_data),
                        sensitive_cleared_at=version.sensitive_cleared_at,
                        materials=[
                            RensheMaterialMetadataResponse.model_validate(material)
                            for material in materials_by_version.get(version.id, [])
                        ],
                        reviews=[
                            RensheReviewResponse.model_validate(review)
                            for review in reviews_by_version.get(version.id, [])
                        ],
                    )
                    for version in versions
                ],
                payment_summary=await payment_summary(db, order, application),
                current_order_id=order.id if order else None,
                current_order_status=order.status if order else None,
                current_refund_id=refund.id if refund else None,
                current_refund_status=refund.status if refund else None,
                current_refund_last_error=refund.last_error if refund else None,
                current_refund_retry_count=refund.retry_count if refund else None,
            )
        if actor_id is not None:
            await record_best_effort_audit(
                actor_type="admin",
                actor_id=actor_id,
                action="application.view",
                object_type="application",
                object_id=application_id,
                application_id=application_id,
                result="succeeded",
                summary={"version_count": len(payload.versions)},
            )
        return payload

    async def review(
        self,
        *,
        reviewer_id: int,
        application_id: int,
        stage: str,
        data: RensheReviewCreate,
    ) -> RensheReviewResponse:
        if stage not in {"initial", "external"}:
            raise ValidationException("不支持的审核阶段")
        expected_status = {
            "initial": "pending_initial_review",
            "external": "pending_external_review",
        }[stage]
        target_status = {
            ("initial", "approved"): "pending_external_review",
            ("initial", "rejected"): "initial_rejected",
            ("external", "approved"): "external_approved",
            ("external", "rejected"): "external_rejected",
        }[(stage, data.decision)]

        async with get_db_ctx() as db:
            order = await db.scalar(
                select(Order)
                .where(
                    Order.application_id == application_id,
                )
                .order_by(Order.id.desc())
                .with_for_update()
                .limit(1)
            )
            application = await db.scalar(
                select(RensheApplication)
                .where(RensheApplication.id == application_id)
                .with_for_update()
            )
            if application is None:
                raise NotFoundException("人社报名")
            if application.frozen_at is not None:
                raise ConflictException("退款处理中，报名已冻结")
            if application.status != expected_status:
                raise ConflictException("当前报名状态不允许执行该审核")
            if application.current_version_id is None:
                raise ConflictException("报名缺少当前提交版本")
            if data.expected_version_id is not None and data.expected_version_id != application.current_version_id:
                raise ConflictException("报名材料版本已变化，请刷新后重新审核")

            await require_review_payment(db, order, application)

            export_item = None
            if stage == "external":
                export_item = await self._current_successful_export_item(
                    db,
                    plan_id=application.plan_id,
                    application_id=application.id,
                    version_id=application.current_version_id,
                )
                if data.decision == "approved" and export_item is None:
                    raise ConflictException("当前资料版本尚未成功导出，不能登记外审通过")

            now = self._now()
            from app.services.renshe_graduated import is_self_reported, validate_review
            plan = await db.get(Plan, application.plan_id)
            version = await db.get(RensheApplicationVersion, application.current_version_id)
            materials = list(await db.scalars(select(RensheMaterial).where(RensheMaterial.version_id == version.id)))
            requirements = await resolve_requirements(db, plan, version, materials)
            validate_review(data, stage=stage, now=now, version_id=version.id, requirements=requirements)
            config = await version_configuration(db, plan, version)
            if is_self_reported(config):
                if stage == "initial" and data.decision == "approved":
                    from app.services.renshe_reporting import validate_snapshot, validate_reporting
                    version = await db.get(RensheApplicationVersion, application.current_version_id)
                    policy = await validate_snapshot(db, plan, version.form_data, config=config)
                    validate_reporting(version.form_data.get("reporting_info"), policy, config=config)
            application.correction_due_at = data.correction_due_at if data.decision == "rejected" else None
            review = RensheReview(
                application_id=application.id,
                version_id=application.current_version_id,
                stage=stage,
                decision=data.decision,
                reason=data.reason,
                required_changes=data.required_changes,
                correction_due_at=data.correction_due_at if data.decision == "rejected" else None,
                checklist=data.checklist,
                checklist_snapshot=checklist_snapshot(requirements) if stage == "initial" and data.decision == "approved" else None,
                reviewer_id=reviewer_id,
                reviewed_at=now,
                export_item_id=export_item.id if export_item else None,
            )
            db.add(review)
            try:
                assert_application_transition(application.status, target_status)
            except ValueError as exc:
                raise ConflictException("当前报名状态不允许推进审核结果") from exc
            application.status = target_status
            if stage == "initial":
                application.initial_reviewed_at = now
            else:
                application.external_reviewed_at = now
            await db.flush()
            db.add(
                RensheAuditLog(
                    actor_type="admin",
                    actor_id=reviewer_id,
                    action=f"review.{stage}.{data.decision}",
                    object_type="review",
                    object_id=review.id,
                    application_id=application.id,
                    version_id=application.current_version_id,
                    result="succeeded",
                    summary={
                        "review_scope": "info",
                        "stage": stage,
                        "decision": data.decision,
                    },
                )
            )
            await db.commit()
            await db.refresh(review)
            return RensheReviewResponse.model_validate(review)

    async def return_for_correction(
        self,
        *,
        reviewer_id: int,
        application_id: int,
        data: RensheReviewCreate,
    ) -> RensheReviewResponse:
        if data.decision != "rejected":
            raise ValidationException("打回补正只能选择驳回")
        allowed_statuses = {"pending_external_review", "external_approved"}
        async with get_db_ctx() as db:
            order = await db.scalar(select(Order).where(Order.application_id == application_id).order_by(Order.id.desc()).limit(1).with_for_update())
            application = await db.scalar(
                select(RensheApplication)
                .where(RensheApplication.id == application_id)
                .with_for_update()
            )
            if application is None:
                raise NotFoundException("人社报名")
            if application.frozen_at is not None:
                raise ConflictException("退款处理中，不能打回补正")
            await require_review_payment(db, order, application)
            if application.status not in allowed_statuses:
                raise ConflictException("当前报名状态不能打回补正")
            if application.current_version_id is None:
                raise ConflictException("报名缺少当前提交版本")
            if data.expected_version_id is not None and data.expected_version_id != application.current_version_id:
                raise ConflictException("报名材料版本已变化，请刷新后重新审核")

            from_status = application.status
            now = self._now()
            from app.services.renshe_graduated import validate_review
            plan = await db.get(Plan, application.plan_id)
            version = await db.get(RensheApplicationVersion, application.current_version_id)
            materials = list(await db.scalars(select(RensheMaterial).where(RensheMaterial.version_id == version.id)))
            requirements = await resolve_requirements(db, plan, version, materials)
            validate_review(data, stage="initial", now=now, version_id=version.id, requirements=requirements)
            application.correction_due_at = data.correction_due_at
            review = RensheReview(
                application_id=application.id,
                version_id=application.current_version_id,
                stage="initial",
                decision="rejected",
                reason=data.reason,
                required_changes=data.required_changes,
                correction_due_at=data.correction_due_at,
                reviewer_id=reviewer_id,
                reviewed_at=now,
            )
            db.add(review)
            try:
                assert_application_transition(application.status, "initial_rejected")
            except ValueError as exc:
                raise ConflictException("当前报名状态不允许打回补正") from exc
            application.status = "initial_rejected"
            application.initial_reviewed_at = now
            await db.flush()
            db.add(
                RensheAuditLog(
                    actor_type="admin",
                    actor_id=reviewer_id,
                    action="review.return_for_correction",
                    object_type="review",
                    object_id=review.id,
                    application_id=application.id,
                    version_id=application.current_version_id,
                    result="succeeded",
                    summary={
                        "review_scope": "info",
                        "from_status": from_status,
                        "to_status": "initial_rejected",
                    },
                )
            )
            await db.commit()
            await db.refresh(review)
            return RensheReviewResponse.model_validate(review)

    async def batch_external_review(
        self,
        *,
        reviewer_id: int,
        data: RensheBatchExternalReviewRequest,
    ) -> list[RensheBatchExternalReviewResult]:
        if data.decision == "rejected" and (
            not data.reason or not data.reason.strip() or not data.required_changes
        ):
            raise ValidationException("外审驳回必须填写原因和待修改项")
        review_data = RensheReviewCreate(
            decision=data.decision,
            reason=data.reason,
            required_changes=data.required_changes,
            correction_due_at=data.correction_due_at,
        )
        results: list[RensheBatchExternalReviewResult] = []
        for target in data.targets:
            try:
                if data.decision == "approved":
                    async with get_db_ctx() as db:
                        order = await db.scalar(select(Order).where(Order.application_id == target.application_id).order_by(Order.id.desc()).limit(1).with_for_update())
                        application = await db.scalar(select(RensheApplication).where(RensheApplication.id == target.application_id).with_for_update())
                        await require_review_payment(db, order, application)
                        if application is not None and application.status == "external_approved" and application.current_version_id == target.version_id:
                            results.append(RensheBatchExternalReviewResult(application_id=target.application_id, success=True, status="skipped", reason="当前版本已外审通过，本次跳过"))
                            continue
                review = await self.review(
                    reviewer_id=reviewer_id,
                    application_id=target.application_id,
                    stage="external",
                    data=review_data.model_copy(update={"expected_version_id": target.version_id}),
                )
                results.append(
                    RensheBatchExternalReviewResult(
                        application_id=target.application_id,
                        success=True,
                        status="success",
                        review=review,
                    )
                )
            except (
                BusinessException,
                ConflictException,
                NotFoundException,
                ValidationException,
            ) as exc:
                results.append(
                    RensheBatchExternalReviewResult(
                        application_id=target.application_id,
                        success=False,
                        status="failed",
                        reason=str(exc),
                    )
                )
        return results

    async def correct_review(
        self,
        *,
        super_admin_id: int,
        review_id: int,
        data: RensheReviewCorrectionCreate,
    ) -> RensheReviewCorrectionResponse:
        async with get_db_ctx() as db:
            refs = await db.get(RensheReview, review_id)
            if refs is None:
                raise NotFoundException("人社审核记录")
            order = await db.scalar(select(Order).where(Order.application_id == refs.application_id).order_by(Order.id.desc()).limit(1).with_for_update())
            await db.scalar(select(RensheApplication).where(RensheApplication.id == refs.application_id).with_for_update())
            review = await db.scalar(
                select(RensheReview)
                .where(RensheReview.id == review_id)
                .with_for_update()
            )
            if review is None:
                raise NotFoundException("人社审核记录")
            application = await db.scalar(
                select(RensheApplication)
                .where(RensheApplication.id == review.application_id)
                .with_for_update()
            )
            if application is None:
                raise NotFoundException("人社报名")
            if application.frozen_at is not None:
                raise ConflictException("退款处理中，不能更正审核结果")
            await require_review_payment(db, order, application)
            if application.current_version_id != review.version_id:
                raise ConflictException("该审核版本已被后续重提替代，不能更正")
            from app.services.renshe_graduated import is_self_reported
            plan = await db.get(Plan, application.plan_id)
            version = await db.get(RensheApplicationVersion, review.version_id)
            config = (
                await version_configuration(db, plan, version)
                if version is not None
                else None
            )
            if is_self_reported(config or {}):
                raise ConflictException("本申报路径请使用打回补正和逐项重新初审，以保留完整核验与期限记录")

            if data.to_decision == "approved" and review.stage == "initial":
                snapshot = review.checklist_snapshot
                if not snapshot or snapshot.get("version_id") != review.version_id or set(review.checklist or {}) != {item["key"] for item in snapshot.get("checks", [])} or not all(value is True for value in (review.checklist or {}).values()):
                    raise ConflictException("该记录缺少完整逐项核验快照，请补正后重新初审，不能直接更正为通过")

            latest_correction = await db.scalar(
                select(RensheReviewCorrection)
                .where(RensheReviewCorrection.review_id == review.id)
                .order_by(RensheReviewCorrection.id.desc())
                .limit(1)
            )
            current_decision = (
                latest_correction.to_decision if latest_correction else review.decision
            )
            if current_decision == data.to_decision:
                raise ConflictException("更正结果与当前有效结果相同")

            expected_status = {
                ("initial", "approved"): "pending_external_review",
                ("initial", "rejected"): "initial_rejected",
                ("external", "approved"): "external_approved",
                ("external", "rejected"): "external_rejected",
            }[(review.stage, current_decision)]
            target_status = {
                ("initial", "approved"): "pending_external_review",
                ("initial", "rejected"): "initial_rejected",
                ("external", "approved"): "external_approved",
                ("external", "rejected"): "external_rejected",
            }[(review.stage, data.to_decision)]
            if application.status != expected_status:
                raise ConflictException("报名已进入后续流程，不能直接更正该审核")

            before = {"application_status": application.status, "decision": current_decision}
            application.status = target_status
            after = {"application_status": target_status, "decision": data.to_decision}
            correction = RensheReviewCorrection(
                review_id=review.id,
                application_id=application.id,
                corrected_by_admin_id=super_admin_id,
                from_decision=current_decision,
                to_decision=data.to_decision,
                reason=data.reason.strip(),
                state_before=before,
                state_after=after,
            )
            db.add(correction)
            await db.flush()
            db.add(
                RensheAuditLog(
                    actor_type="admin",
                    actor_id=super_admin_id,
                    action="review.correct",
                    object_type="review_correction",
                    object_id=correction.id,
                    application_id=application.id,
                    version_id=review.version_id,
                    result="succeeded",
                    summary={
                        "review_scope": "info",
                        "from": current_decision,
                        "to": data.to_decision,
                    },
                )
            )
            await db.commit()
            await db.refresh(correction)
            return RensheReviewCorrectionResponse.model_validate(correction)

    @staticmethod
    async def _successful_export_rows(
        db, application_ids: list[int]
    ) -> dict[int, dict[str, object]]:
        if not application_ids:
            return {}
        rows = (
            await db.execute(
                select(
                    RensheExportItem.application_id,
                    RensheExportItem.version_id,
                    RensheExportJob.id.label("job_id"),
                    RensheExportJob.generation_no,
                    RensheExportJob.finished_at,
                )
                .join(RensheExportJob, RensheExportJob.id == RensheExportItem.job_id)
                .where(
                    RensheExportItem.application_id.in_(application_ids),
                    RensheExportItem.status == "succeeded",
                    RensheExportJob.status == "succeeded",
                )
                .order_by(
                    RensheExportItem.application_id,
                    RensheExportJob.generation_no.desc(),
                    RensheExportItem.id.desc(),
                )
            )
        ).all()
        snapshots: dict[int, dict[str, object]] = {}
        for row in rows:
            app_id = int(row.application_id)
            if app_id not in snapshots:
                snapshots[app_id] = {
                    "version_id": row.version_id,
                    "job_id": row.job_id,
                    "generation_no": row.generation_no,
                    "finished_at": row.finished_at,
                }
        return snapshots

    @staticmethod
    async def _current_successful_export_item(
        db,
        *,
        plan_id: int,
        application_id: int,
        version_id: int,
    ) -> RensheExportItem | None:
        return await db.scalar(
            select(RensheExportItem)
            .join(RensheExportJob, RensheExportJob.id == RensheExportItem.job_id)
            .where(
                RensheExportJob.plan_id == plan_id,
                RensheExportItem.application_id == application_id,
                RensheExportItem.version_id == version_id,
                RensheExportItem.status == "succeeded",
                RensheExportJob.status == "succeeded",
            )
            .order_by(RensheExportJob.generation_no.desc(), RensheExportItem.id.desc())
            .limit(1)
        )
