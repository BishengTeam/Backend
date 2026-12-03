from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from app.middleware.auth import require_permission, require_reauthenticated_admin, require_super_admin
from app.schemas.common import APIResponse, PaginatedData, PaginatedDataWithCounts, success
from app.schemas.nisp import (
    NispExportCreate,
    NispExportItemResponse,
    NispExportJobResponse,
    NispExportPrecheckRequest,
    NispExportPrecheckResponse,
    NispRefundResponse,
    NispRefundRejectRequest,
    NispExamBatchCreate,
    NispExamBatchResponse,
    NispExamBatchUpdate,
    NispRegistrationResponse,
    NispReviewBatchOption,
    NispReviewDecisionRequest,
    NispRejectRefundRequest,
    NispFinalReviewRequest,
    NispBatchFinalReviewRequest,
    NispBatchFinalReviewResponse,
    NispExamBatchFullCreate,
    NispBatchAuditItem,
    NispBatchReschedule,
    NispBatchReschedulePreview,
)
from app.services.nisp_admin import NispAdminService
from app.services.nisp_export import NispExportService
from app.services.nisp_refund import NispRefundService
from app.services.nisp_registration import NispRegistrationService
from app.services.certification_final_review import NispFinalReviewService

router = APIRouter(prefix="/nisp", tags=["管理后台-NISP认证"])
_service = NispAdminService()


@router.get("/batches", response_model=APIResponse[PaginatedData[NispExamBatchResponse]])
async def list_batches(
    keyword: str | None = Query(None, max_length=64),
    level: str | None = Query(None, pattern="^[12]$"),
    status: str | None = Query(None, max_length=32),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=2000),
    _admin=Depends(require_permission("cert:nisp")),
) -> APIResponse[PaginatedData[NispExamBatchResponse]]:
    items, total = await _service.list_batches(
        keyword=keyword,
        level=level,
        status=status,
        page=page,
        page_size=page_size,
    )
    return success(data=PaginatedData(items=items, total=total, page=page, page_size=page_size))


@router.post("/batches/full", response_model=APIResponse[NispExamBatchResponse])
async def create_full_batch(
    body: NispExamBatchFullCreate,
    admin=Depends(require_permission("cert:nisp")),
) -> APIResponse[NispExamBatchResponse]:
    """Create a NISP Plan and level-specific batch in one transaction."""
    return success(data=await _service.create_full_batch(body, admin_id=admin.id))


@router.post("/batches", response_model=APIResponse[NispExamBatchResponse])
async def create_batch(
    body: NispExamBatchCreate,
    admin=Depends(require_permission("cert:nisp")),
) -> APIResponse[NispExamBatchResponse]:
    return success(data=await _service.create_batch(body, admin_id=admin.id))


@router.get("/batches/{batch_id}", response_model=APIResponse[NispExamBatchResponse])
async def get_batch(
    batch_id: int,
    _admin=Depends(require_permission("cert:nisp")),
) -> APIResponse[NispExamBatchResponse]:
    return success(data=await _service.get_batch(batch_id))


@router.put("/batches/{batch_id}", response_model=APIResponse[NispExamBatchResponse])
async def update_batch(
    batch_id: int,
    body: NispExamBatchUpdate,
    admin=Depends(require_permission("cert:nisp")),
) -> APIResponse[NispExamBatchResponse]:
    return success(data=await _service.update_batch(batch_id, body, admin_id=admin.id))


@router.post("/batches/{batch_id}/publish", response_model=APIResponse[NispExamBatchResponse])
async def publish_batch(
    batch_id: int,
    admin=Depends(require_permission("cert:nisp")),
) -> APIResponse[NispExamBatchResponse]:
    return success(data=await _service.publish_batch(batch_id, admin_id=admin.id))


@router.post("/batches/{batch_id}/close-registration", response_model=APIResponse[NispExamBatchResponse])
async def close_registration(
    batch_id: int,
    admin=Depends(require_permission("cert:nisp")),
) -> APIResponse[NispExamBatchResponse]:
    return success(data=await _service.close_registration(batch_id, admin_id=admin.id))


@router.post("/batches/{batch_id}/cancel", response_model=APIResponse[NispExamBatchResponse])
async def cancel_batch(
    batch_id: int,
    admin=Depends(require_super_admin),
) -> APIResponse[NispExamBatchResponse]:
    return success(data=await _service.cancel_batch(batch_id, admin_id=admin.id))


@router.get(
    "/batches/{batch_id}/reschedule-preview",
    response_model=APIResponse[NispBatchReschedulePreview],
)
async def reschedule_preview(
    batch_id: int,
    _admin=Depends(require_permission("cert:nisp")),
) -> APIResponse[NispBatchReschedulePreview]:
    return success(data=await _service.reschedule_preview(batch_id))


@router.put(
    "/batches/{batch_id}/schedule",
    response_model=APIResponse[NispExamBatchResponse],
)
async def reschedule_batch(
    batch_id: int,
    body: NispBatchReschedule,
    admin=Depends(require_permission("cert:nisp")),
) -> APIResponse[NispExamBatchResponse]:
    return success(
        data=await _service.reschedule_batch(batch_id, body, admin_id=admin.id),
        message="NISP 批次改期已保存",
    )


@router.get(
    "/batches/{batch_id}/audit",
    response_model=APIResponse[PaginatedData[NispBatchAuditItem]],
)
async def list_batch_audit(
    batch_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    _admin=Depends(require_permission("cert:nisp")),
) -> APIResponse[PaginatedData[NispBatchAuditItem]]:
    items, total = await _service.list_batch_audit(
        batch_id, page=page, page_size=page_size
    )
    return success(
        data=PaginatedData(
            items=items, total=total, page=page, page_size=page_size
        )
    )


@router.get("/review-batch-options", response_model=APIResponse[PaginatedData[NispReviewBatchOption]])
async def list_review_batch_options(
    keyword: str | None = Query(None, max_length=64),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=2000),
    _admin=Depends(require_permission("cert:nisp")),
) -> APIResponse[PaginatedData[NispReviewBatchOption]]:
    items, total = await _service.list_review_batch_options(
        keyword=keyword,
        page=page,
        page_size=page_size,
    )
    return success(data=PaginatedData(items=items, total=total, page=page, page_size=page_size))


@router.get("/registrations", response_model=APIResponse[PaginatedData[NispRegistrationResponse]])
async def list_registrations(
    batch_id: int | None = Query(None),
    level: str | None = Query(None),
    status: str | None = Query(None),
    payment_state: str | None = Query(None, pattern="^(awaiting_proof|under_review|returned|exception|confirmed|closed)$"),
    keyword: str | None = Query(None, max_length=64),
    has_valid_export: bool | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=2000),
    _admin=Depends(require_permission("cert:nisp")),
) -> APIResponse[PaginatedData[NispRegistrationResponse]]:
    items, total = await _service.list_registrations(
        batch_id=batch_id,
        level=level,
        status=status,
        keyword=keyword,
        payment_state=payment_state,
        has_valid_export=has_valid_export,
        page=page,
        page_size=page_size,
    )
    return success(data=PaginatedData(items=items, total=total, page=page, page_size=page_size))


@router.get(
    "/registrations/{registration_id}",
    response_model=APIResponse[NispRegistrationResponse],
)
async def get_registration(
    registration_id: int,
    _admin=Depends(require_permission("cert:nisp")),
) -> APIResponse[NispRegistrationResponse]:
    """Get one registration with current and historical review materials."""
    return success(
        data=await NispRegistrationService().get_admin_registration(registration_id)
    )


@router.post("/registrations/{registration_id}/review", response_model=APIResponse[NispRegistrationResponse])
async def review_registration(
    registration_id: int,
    body: NispReviewDecisionRequest,
    _admin=Depends(require_permission("cert:nisp")),
) -> APIResponse[NispRegistrationResponse]:
    return success(data=await _service.review(admin_id=_admin.id, registration_id=registration_id, data=body))


@router.post(
    "/registrations/{registration_id}/reject",
    response_model=APIResponse[NispRegistrationResponse],
)
async def reject_registration(
    registration_id: int,
    body: NispRejectRefundRequest,
    admin=Depends(require_permission("nisp:info_review")),
    _reauth=Depends(require_reauthenticated_admin),
) -> APIResponse[NispRegistrationResponse]:
    return success(
        data=await NispRegistrationService().reject_and_refund(
            admin_id=admin.id,
            registration_id=registration_id,
            data=body,
            approve_refund=False,
        )
    )


@router.post(
    "/registrations/{registration_id}/reject-refund",
    response_model=APIResponse[NispRegistrationResponse],
    deprecated=True,
)
async def reject_registration_and_refund(
    registration_id: int,
    body: NispRejectRefundRequest,
    _review_admin=Depends(require_permission("nisp:info_review")),
    _refund_admin=Depends(require_permission("nisp:payment_review")),
    _reauth_admin=Depends(require_reauthenticated_admin),
) -> APIResponse[NispRegistrationResponse]:
    return success(
        data=await NispRegistrationService().reject_and_refund(
            admin_id=_review_admin.id,
            registration_id=registration_id,
            data=body,
        )
    )


@router.post(
    "/registrations/{registration_id}/final-review",
    response_model=APIResponse[NispRegistrationResponse],
)
async def final_review_registration(
    registration_id: int,
    body: NispFinalReviewRequest,
    _review_admin=Depends(require_permission("cert:nisp")),
    _reauth_admin=Depends(require_reauthenticated_admin),
) -> APIResponse[NispRegistrationResponse]:
    return success(
        data=await NispFinalReviewService().review(
            admin_id=_review_admin.id,
            registration_id=registration_id,
            data=body,
        )
    )


@router.post(
    "/final-reviews/batch",
    response_model=APIResponse[NispBatchFinalReviewResponse],
)
async def batch_final_review(
    body: NispBatchFinalReviewRequest,
    _review_admin=Depends(require_permission("cert:nisp")),
    _reauth_admin=Depends(require_reauthenticated_admin),
) -> APIResponse[NispBatchFinalReviewResponse]:
    return success(
        data=await NispFinalReviewService().review_batch(
            admin_id=_review_admin.id,
            data=body,
        )
    )


@router.post("/export", response_model=APIResponse[NispExportJobResponse])
async def create_export_job(
    body: NispExportCreate,
    _admin=Depends(require_permission("cert:nisp")),
):
    """Create an async NISP export job."""
    result = await NispExportService().create_job(
        admin_id=_admin.id,
        batch_id=body.batch_id,
        level=body.level,
        include_statuses=body.include_statuses,
        registration_ids=body.registration_ids,
    )
    return success(data=result)


@router.post("/export/precheck", response_model=APIResponse[NispExportPrecheckResponse])
async def precheck_export(
    body: NispExportPrecheckRequest,
    _admin=Depends(require_permission("cert:nisp")),
):
    """Precheck selectable NISP registrations for a full package export."""
    return success(data=await NispExportService().precheck(body))


@router.get("/export/jobs", response_model=APIResponse[PaginatedData[NispExportJobResponse]])
async def list_export_jobs(
    batch_id: int | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=2000),
    _admin=Depends(require_permission("cert:nisp")),
):
    """List NISP export jobs."""
    items, total = await NispExportService().list_jobs(
        batch_id=batch_id, page=page, page_size=page_size
    )
    return success(data=PaginatedData(items=items, total=total, page=page, page_size=page_size))


@router.get(
    "/export/jobs/{job_id}/items",
    response_model=APIResponse[PaginatedData[NispExportItemResponse]],
)
async def list_export_job_items(
    job_id: int,
    current_status: str | None = Query(None),
    is_valid: bool | None = Query(None),
    keyword: str | None = Query(None, max_length=64),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=2000),
    _admin=Depends(require_permission("cert:nisp")),
):
    """List the frozen registration items belonging to one NISP export job."""
    return success(
        data=await NispExportService().list_items(
            job_id=job_id,
            current_status=current_status,
            is_valid=is_valid,
            keyword=keyword,
            page=page,
            page_size=page_size,
        )
    )


@router.get("/export/jobs/{job_id}/signed-url", response_model=APIResponse)
async def get_export_signed_url(
    job_id: int,
    _admin=Depends(require_permission("cert:nisp")),
):
    """Get a signed download URL for a completed export."""
    from app.schemas.nisp import NispSignedUrlResponse
    url = await NispExportService().signed_url(job_id)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    return success(data=NispSignedUrlResponse(url=url, expires_at=expires_at))


@router.get("/refunds", response_model=APIResponse[PaginatedDataWithCounts[NispRefundResponse]])
async def list_refunds(
    registration_id: int | None = Query(None, ge=1),
    batch_id: int | None = Query(None, ge=1),
    keyword: str | None = Query(None, max_length=64),
    reason_code: str | None = Query(None, max_length=64),
    request_kind: str | None = Query(None, max_length=24),
    requested_at_start: datetime | None = Query(None),
    requested_at_end: datetime | None = Query(None),
    group: str | None = Query(None, pattern="^(pending|processing|abnormal)$"),
    status: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=2000),
    _admin=Depends(require_permission("nisp:payment_review")),
):
    """List NISP refund requests."""
    result = await NispRefundService().list_refunds(
        registration_id=registration_id,
        batch_id=batch_id,
        keyword=keyword,
        reason_code=reason_code,
        request_kind=request_kind,
        requested_at_start=requested_at_start,
        requested_at_end=requested_at_end,
        group=group,
        status=status,
        page=page,
        page_size=page_size,
    )
    return success(data=result)


@router.post("/refunds/{refund_id}/confirm", response_model=APIResponse[NispRefundResponse])
async def confirm_refund(
    refund_id: int,
    _admin=Depends(require_permission("nisp:payment_review")),
    _reauth=Depends(require_reauthenticated_admin),
):
    """Confirm and process a NISP refund."""
    result = await NispRefundService().confirm(
        admin_id=_admin.id, refund_id=refund_id
    )
    return success(data=result)


@router.post(
    "/refunds/{refund_id}/reject",
    response_model=APIResponse[NispRefundResponse],
)
async def reject_refund(
    refund_id: int,
    body: NispRefundRejectRequest,
    _admin=Depends(require_permission("nisp:payment_review")),
    _reauth=Depends(require_reauthenticated_admin),
):
    """Reject a pending NISP refund and return the registration to correction."""
    result = await NispRefundService().reject(
        admin_id=_admin.id, refund_id=refund_id, reason=body.reason
    )
    return success(data=result, message="NISP 退款已驳回")


@router.post(
    "/refunds/{refund_id}/reconcile",
    response_model=APIResponse[NispRefundResponse],
    deprecated=True,
    summary="[已停用] 查询微信退款结果",
    description="微信支付已停用，退款以线下退款登记为准。",
    responses={410: {"description": "微信支付已停用（40205）"}},
)
async def reconcile_refund(
    refund_id: int,
    _admin=Depends(require_permission("nisp:payment_review")),
):
    """Retired: WeChat Pay is no longer provisioned."""

    from app.contracts.payment import (
        WECHAT_PAY_RETIRED_CODE,
        WECHAT_PAY_RETIRED_MESSAGE,
    )
    from app.port.exceptions import RetiredFeatureException

    raise RetiredFeatureException(
        WECHAT_PAY_RETIRED_MESSAGE,
        code=WECHAT_PAY_RETIRED_CODE,
    )
