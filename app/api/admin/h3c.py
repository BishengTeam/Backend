from datetime import datetime

from fastapi import APIRouter, Depends, Path, Query

from app.api.admin.error_contracts import admin_error_contract
from app.middleware.auth import (
    require_permission,
    require_reauthenticated_admin,
    require_super_admin,
)
from app.schemas.common import APIResponse, PaginatedData, PaginatedDataWithCounts, success
from app.schemas.h3c_registration import (
    H3cCloseRequest,
    H3cExamBatchCreate,
    H3cExamBatchResponse,
    H3cExamBatchUpdate,
    H3cExportCreate,
    H3cExportItemResponse,
    H3cExportJobResponse,
    H3cExportPrecheckRequest,
    H3cExportPrecheckResponse,
    H3cRefundConfirmRequest,
    H3cRefundRejectRequest,
    H3cRefundResponse,
    H3cRegistrationResponse,
    H3cReviewDecision,
    H3cRejectRefundRequest,
    H3cFinalReviewRequest,
    H3cBatchFinalReviewRequest,
    H3cBatchFinalReviewResponse,
    H3cSignedUrlResponse,
)
from app.services.h3c_admin import H3cAdminBatchService
from app.services.h3c_export import H3cExportService
from app.services.h3c_refund import H3cRefundService
from app.services.h3c_registration import H3cRegistrationService
from app.services.certification_final_review import H3cFinalReviewService


router = APIRouter(prefix="/cert-products/h3c", tags=["管理后台-H3C 认证"])


@router.post(
    "/batches",
    response_model=APIResponse[H3cExamBatchResponse],
    summary="创建 H3C 考试批次",
    **admin_error_contract("40001", "40100", "40101", "40200", "40201", "50000"),
)
async def create_batch(
    body: H3cExamBatchCreate,
    admin=Depends(require_permission("cert:h3c")),
) -> APIResponse[H3cExamBatchResponse]:
    return success(
        data=await H3cAdminBatchService().create_batch(admin_id=admin.id, data=body)
    )


@router.get(
    "/batches",
    response_model=APIResponse[PaginatedData[H3cExamBatchResponse]],
    summary="H3C 考试批次列表",
    **admin_error_contract("40001", "40100", "40101", "50000"),
)
async def list_batches(
    keyword: str | None = Query(None, max_length=64),
    status: str | None = Query(None),
    certification_code: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=2000),
    _admin=Depends(require_permission("cert:h3c")),
) -> APIResponse[PaginatedData[H3cExamBatchResponse]]:
    return success(
        data=await H3cAdminBatchService().list_batches(
            keyword=keyword,
            status=status,
            certification_code=certification_code,
            page=page,
            page_size=page_size,
        )
    )


@router.get(
    "/batches/{batch_id}",
    response_model=APIResponse[H3cExamBatchResponse],
    summary="H3C 考试批次详情",
    **admin_error_contract("40001", "40100", "40101", "40300", "50000"),
)
async def get_batch(
    batch_id: int = Path(..., gt=0),
    _admin=Depends(require_permission("cert:h3c")),
) -> APIResponse[H3cExamBatchResponse]:
    return success(data=await H3cAdminBatchService().get_batch(batch_id))


@router.put(
    "/batches/{batch_id}",
    response_model=APIResponse[H3cExamBatchResponse],
    summary="编辑草稿 H3C 考试批次",
    **admin_error_contract("40001", "40100", "40101", "40200", "40201", "40300", "50000"),
)
async def update_batch(
    body: H3cExamBatchUpdate,
    batch_id: int = Path(..., gt=0),
    admin=Depends(require_permission("cert:h3c")),
) -> APIResponse[H3cExamBatchResponse]:
    return success(
        data=await H3cAdminBatchService().update_batch(
            admin_id=admin.id,
            batch_id=batch_id,
            data=body,
        )
    )


@router.post(
    "/batches/{batch_id}/publish",
    response_model=APIResponse[H3cExamBatchResponse],
    summary="发布 H3C 考试批次",
    **admin_error_contract("40100", "40101", "40200", "40201", "40300", "50000"),
)
async def publish_batch(
    batch_id: int = Path(..., gt=0),
    admin=Depends(require_permission("cert:h3c")),
) -> APIResponse[H3cExamBatchResponse]:
    return success(
        data=await H3cAdminBatchService().publish_batch(
            admin_id=admin.id,
            batch_id=batch_id,
        ),
        message="H3C 考试批次已发布",
    )


@router.post(
    "/batches/{batch_id}/close-registration",
    response_model=APIResponse[H3cExamBatchResponse],
    summary="关闭 H3C 批次报名",
    **admin_error_contract("40100", "40101", "40200", "40201", "40300", "50000"),
)
async def close_registration(
    batch_id: int = Path(..., gt=0),
    admin=Depends(require_permission("cert:h3c")),
) -> APIResponse[H3cExamBatchResponse]:
    return success(
        data=await H3cAdminBatchService().close_registration(
            admin_id=admin.id,
            batch_id=batch_id,
        ),
        message="H3C 批次报名已关闭",
    )


@router.post(
    "/batches/{batch_id}/finalize",
    response_model=APIResponse[H3cExamBatchResponse],
    summary="结束 H3C 考试批次",
    **admin_error_contract("40100", "40101", "40200", "40201", "40300", "50000"),
)
async def finalize_batch(
    batch_id: int = Path(..., gt=0),
    admin=Depends(require_permission("cert:h3c")),
) -> APIResponse[H3cExamBatchResponse]:
    return success(
        data=await H3cAdminBatchService().finalize_batch(
            admin_id=admin.id,
            batch_id=batch_id,
        ),
        message="H3C 考试批次已结束",
    )


@router.post(
    "/batches/{batch_id}/archive",
    response_model=APIResponse[H3cExamBatchResponse],
    summary="归档 H3C 考试批次",
    **admin_error_contract("40100", "40101", "40200", "40201", "40300", "50000"),
)
async def archive_batch(
    batch_id: int = Path(..., gt=0),
    admin=Depends(require_permission("cert:h3c")),
) -> APIResponse[H3cExamBatchResponse]:
    return success(
        data=await H3cAdminBatchService().archive_batch(
            admin_id=admin.id,
            batch_id=batch_id,
        ),
        message="H3C 考试批次已归档",
    )


@router.post(
    "/batches/{batch_id}/cancel",
    response_model=APIResponse[H3cExamBatchResponse],
    summary="取消 H3C 考试批次",
    **admin_error_contract("40100", "40101", "40200", "40201", "40300", "50000"),
)
async def cancel_batch(
    batch_id: int = Path(..., gt=0),
    _authorized=Depends(require_super_admin),
    admin=Depends(require_reauthenticated_admin),
) -> APIResponse[H3cExamBatchResponse]:
    # Reauthentication is role-independent but does not replace the preset
    # permission check required by the fixed-role model.
    return success(
        data=await H3cAdminBatchService().cancel_batch(
            admin_id=admin.id,
            batch_id=batch_id,
        ),
        message="H3C 考试批次已取消",
    )


@router.get(
    "/registrations",
    response_model=APIResponse[PaginatedData[H3cRegistrationResponse]],
    summary="H3C 报名列表",
    **admin_error_contract("40001", "40100", "40101", "50000"),
)
async def list_registrations(
    batch_id: int | None = Query(None, gt=0),
    registration_type: str | None = Query(None),
    status: str | None = Query(None),
    payment_state: str | None = Query(None, pattern="^(awaiting_proof|under_review|returned|exception|confirmed|closed)$"),
    keyword: str | None = Query(None, max_length=64),
    has_valid_export: bool | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=2000),
    _admin=Depends(require_permission("cert:h3c")),
) -> APIResponse[PaginatedData[H3cRegistrationResponse]]:
    return success(
        data=await H3cRegistrationService().list_admin_registrations(
            batch_id=batch_id,
            registration_type=registration_type,
            status=status,
            keyword=keyword,
        payment_state=payment_state,
            has_valid_export=has_valid_export,
            page=page,
            page_size=page_size,
        )
    )


@router.get(
    "/registrations/{registration_id}",
    response_model=APIResponse[H3cRegistrationResponse],
    summary="H3C 报名详情",
    **admin_error_contract("40001", "40100", "40101", "40300", "50000"),
)
async def get_registration(
    registration_id: int = Path(..., gt=0),
    _admin=Depends(require_permission("cert:h3c")),
) -> APIResponse[H3cRegistrationResponse]:
    service = H3cRegistrationService()
    return success(data=await service._admin_registration(registration_id))


@router.post(
    "/registrations/{registration_id}/review",
    response_model=APIResponse[H3cRegistrationResponse],
    summary="审核 H3C 报名",
    **admin_error_contract("40001", "40100", "40101", "40200", "40201", "40300", "50000"),
)
async def review_registration(
    body: H3cReviewDecision,
    registration_id: int = Path(..., gt=0),
    admin=Depends(require_permission("cert:h3c")),
) -> APIResponse[H3cRegistrationResponse]:
    return success(
        data=await H3cRegistrationService().review(
            admin_id=admin.id,
            registration_id=registration_id,
            decision_data=body,
        )
    )


@router.post(
    "/registrations/{registration_id}/reject",
    response_model=APIResponse[H3cRegistrationResponse],
    summary="信息审核拒绝 H3C 报名并生成退款申请",
)
async def reject_registration(
    body: H3cRejectRefundRequest,
    registration_id: int = Path(..., gt=0),
    admin=Depends(require_permission("h3c:info_review")),
    _reauth=Depends(require_reauthenticated_admin),
) -> APIResponse[H3cRegistrationResponse]:
    return success(
        data=await H3cRegistrationService().reject_and_refund(
            admin_id=admin.id,
            registration_id=registration_id,
            data=body,
            approve_refund=False,
        )
    )


@router.post(
    "/registrations/{registration_id}/reject-refund",
    response_model=APIResponse[H3cRegistrationResponse],
    summary="[兼容] 拒绝 H3C 报名并授权退款（仅资金审核）",
    deprecated=True,
)
async def reject_registration_and_refund(
    body: H3cRejectRefundRequest,
    registration_id: int = Path(..., gt=0),
    _review_admin=Depends(require_permission("h3c:info_review")),
    _refund_admin=Depends(require_permission("h3c:payment_review")),
    _reauth_admin=Depends(require_reauthenticated_admin),
) -> APIResponse[H3cRegistrationResponse]:
    return success(
        data=await H3cRegistrationService().reject_and_refund(
            admin_id=_review_admin.id,
            registration_id=registration_id,
            data=body,
        )
    )


@router.post(
    "/registrations/{registration_id}/final-review",
    response_model=APIResponse[H3cRegistrationResponse],
    summary="H3C 单人终审",
)
async def final_review_registration(
    body: H3cFinalReviewRequest,
    registration_id: int = Path(..., gt=0),
    _review_admin=Depends(require_permission("cert:h3c")),
    _reauth_admin=Depends(require_reauthenticated_admin),
) -> APIResponse[H3cRegistrationResponse]:
    return success(
        data=await H3cFinalReviewService().review(
            admin_id=_review_admin.id,
            registration_id=registration_id,
            data=body,
        )
    )


@router.post(
    "/final-reviews/batch",
    response_model=APIResponse[H3cBatchFinalReviewResponse],
    summary="H3C 批量终审",
)
async def batch_final_review(
    body: H3cBatchFinalReviewRequest,
    _review_admin=Depends(require_permission("cert:h3c")),
    _reauth_admin=Depends(require_reauthenticated_admin),
) -> APIResponse[H3cBatchFinalReviewResponse]:
    return success(
        data=await H3cFinalReviewService().review_batch(
            admin_id=_review_admin.id,
            data=body,
        )
    )


@router.post(
    "/registrations/{registration_id}/close",
    response_model=APIResponse[H3cRegistrationResponse],
    summary="例外关闭 H3C 报名并发起退款确认",
    **admin_error_contract("40001", "40100", "40101", "40200", "40201", "40300", "50000"),
)
async def close_registration_record(
    body: H3cCloseRequest,
    registration_id: int = Path(..., gt=0),
    _authorized=Depends(require_permission("cert:h3c")),
    admin=Depends(require_reauthenticated_admin),
) -> APIResponse[H3cRegistrationResponse]:
    return success(
        data=await H3cRegistrationService().close_registration(
            admin_id=admin.id,
            registration_id=registration_id,
            reason=body.reason_detail,
        )
    )


@router.get(
    "/refunds",
    response_model=APIResponse[PaginatedDataWithCounts[H3cRefundResponse]],
    summary="H3C 退款任务列表",
    **admin_error_contract("40001", "40100", "40101", "50000"),
)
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
    _admin=Depends(require_permission("h3c:payment_review")),
) -> APIResponse[PaginatedDataWithCounts[H3cRefundResponse]]:
    return success(
        data=await H3cRefundService().list_refunds(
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
    )


@router.post(
    "/refunds/{refund_id}/confirm",
    response_model=APIResponse[H3cRefundResponse],
    summary="确认并发起 H3C 全额退款",
    **admin_error_contract("40001", "40100", "40101", "40200", "40201", "40300", "50000"),
)
async def confirm_refund(
    body: H3cRefundConfirmRequest,
    refund_id: int = Path(..., gt=0),
    _authorized=Depends(require_permission("h3c:payment_review")),
    admin=Depends(require_reauthenticated_admin),
) -> APIResponse[H3cRefundResponse]:
    return success(
        data=await H3cRefundService().confirm(
            admin_id=admin.id,
            refund_id=refund_id,
        ),
        message="H3C 退款已确认提交",
    )


@router.post(
    "/refunds/{refund_id}/reject",
    response_model=APIResponse[H3cRefundResponse],
    summary="流水审核驳回 H3C 退款申请",
)
async def reject_refund(
    body: H3cRefundRejectRequest,
    refund_id: int = Path(..., gt=0),
    _authorized=Depends(require_permission("h3c:payment_review")),
    admin=Depends(require_reauthenticated_admin),
) -> APIResponse[H3cRefundResponse]:
    return success(
        data=await H3cRefundService().reject(
            admin_id=admin.id,
            refund_id=refund_id,
            reason=body.reason,
        ),
        message="H3C 退款已驳回",
    )


@router.post(
    "/exports/precheck",
    response_model=APIResponse[H3cExportPrecheckResponse],
    summary="H3C 完整资料包导出预检",
    **admin_error_contract("40001", "40100", "40101", "40200", "40300", "50000"),
)
async def precheck_export(
    body: H3cExportPrecheckRequest,
    _admin=Depends(require_permission("cert:h3c")),
) -> APIResponse[H3cExportPrecheckResponse]:
    return success(data=await H3cExportService().precheck(body))


@router.get(
    "/exports/{job_id}/items",
    response_model=APIResponse[PaginatedData[H3cExportItemResponse]],
    summary="H3C 导出任务人员清单",
    **admin_error_contract("40001", "40100", "40101", "40300", "50000"),
)
async def list_export_items(
    job_id: int = Path(..., gt=0),
    registration_type: str | None = Query(None),
    current_status: str | None = Query(None),
    is_valid: bool | None = Query(None),
    keyword: str | None = Query(None, max_length=64),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=2000),
    _admin=Depends(require_permission("cert:h3c")),
) -> APIResponse[PaginatedData[H3cExportItemResponse]]:
    return success(
        data=await H3cExportService().list_items(
            job_id=job_id,
            registration_type=registration_type,
            current_status=current_status,
            is_valid=is_valid,
            keyword=keyword,
            page=page,
            page_size=page_size,
        )
    )


@router.post(
    "/exports",
    response_model=APIResponse[H3cExportJobResponse],
    summary="创建 H3C 异步导出任务",
    **admin_error_contract("40001", "40100", "40101", "40200", "40201", "40300", "50000"),
)
async def create_export(
    body: H3cExportCreate,
    admin=Depends(require_permission("cert:h3c")),
) -> APIResponse[H3cExportJobResponse]:
    return success(
        data=await H3cExportService().create_job(admin_id=admin.id, data=body)
    )


@router.get(
    "/exports",
    response_model=APIResponse[PaginatedData[H3cExportJobResponse]],
    summary="H3C 导出任务列表",
    **admin_error_contract("40001", "40100", "40101", "50000"),
)
async def list_exports(
    batch_id: int | None = Query(None, gt=0),
    status: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=2000),
    _admin=Depends(require_permission("cert:h3c")),
) -> APIResponse[PaginatedData[H3cExportJobResponse]]:
    return success(
        data=await H3cExportService().list_jobs(
            batch_id=batch_id,
            status=status,
            page=page,
            page_size=page_size,
        )
    )


@router.get(
    "/exports/{job_id}/download-url",
    response_model=APIResponse[H3cSignedUrlResponse],
    summary="获取 H3C 导出产物短时下载地址",
    **admin_error_contract("40100", "40101", "40200", "40201", "40300", "50000"),
)
async def download_export(
    job_id: int = Path(..., gt=0),
    _authorized=Depends(require_permission("cert:h3c")),
    admin=Depends(require_reauthenticated_admin),
) -> APIResponse[H3cSignedUrlResponse]:
    return success(
        data=await H3cExportService().signed_url(
            admin_id=admin.id,
            job_id=job_id,
        )
    )
