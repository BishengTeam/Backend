"""管理后台 · 换证中心（批次、成绩名单、查询审计、导出）。"""

from typing import Literal

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import Response

from app.middleware.auth import require_any_permission
from app.schemas.cert_exchange import BatchCreateInput, BatchUpdateInput
from app.schemas.common import success
from app.services.cert_exchange import CertExchangeService
from app.services.upload import UploadService

router = APIRouter(prefix="/cert-exchange", tags=["管理后台-换证中心"])
service = CertExchangeService()

# 证书置换不再绑定深信服：读/写分别用 cert_exchange 的大类细粒度权限，
# 兼容历史 cert:sangfor（存量认证管理员仍可访问；以后其他厂商做置换只需
# 授予 cert_exchange:manage）。
read_guard = require_any_permission("cert_exchange:read", "cert:sangfor")
write_guard = require_any_permission("cert_exchange:write", "cert:sangfor")


@router.get("/batches", summary="换证批次列表")
async def batches(_admin=Depends(read_guard)):
    return success(data=await service.admin_batches())


@router.post("/batches", summary="新建换证批次")
async def create_batch(body: BatchCreateInput, admin=Depends(write_guard)):
    return success(data=await service.admin_create_batch(body, admin.id), message="批次已创建")


@router.put("/batches/{batch_id}", summary="修改换证批次")
async def update_batch(batch_id: int, body: BatchUpdateInput, _admin=Depends(write_guard)):
    return success(data=await service.admin_update_batch(batch_id, body), message="批次已保存")


@router.post("/batches/{batch_id}/archive", summary="归档批次")
async def archive_batch(batch_id: int, _admin=Depends(write_guard)):
    return success(
        data=await service.admin_archive_batch(batch_id),
        message="批次已归档，可在回收站查看",
    )


@router.post("/batches/{batch_id}/import/preview", summary="上传成绩表预览")
async def preview_import(
    batch_id: int,
    mode: Literal["append", "replace"] = Query("append"),
    file: UploadFile = File(...),
    _admin=Depends(write_guard),
):
    content = await file.read()
    return success(data=await service.admin_preview_import(batch_id, content, mode=mode))


@router.post("/batches/{batch_id}/import", summary="确认导入成绩表")
async def import_candidates(
    batch_id: int,
    mode: Literal["append", "replace"] = Query("append"),
    file: UploadFile = File(...),
    admin=Depends(write_guard),
):
    content = await file.read()
    return success(
        data=await service.admin_import(
            batch_id, content, mode=mode, admin_id=admin.id
        ),
        message="成绩名单已导入",
    )


@router.get("/batches/{batch_id}/candidates", summary="成绩名单")
async def candidates(
    batch_id: int,
    keyword: str | None = Query(None, max_length=64),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=2000),
    _admin=Depends(read_guard),
):
    return success(
        data=await service.admin_candidates(
            batch_id, keyword=keyword, page=page, page_size=page_size
        )
    )


@router.delete("/batches/{batch_id}/candidates/{candidate_id}", summary="删除单条成绩")
async def delete_candidate(batch_id: int, candidate_id: int, _admin=Depends(write_guard)):
    return success(
        data=await service.admin_delete_candidate(batch_id, candidate_id),
        message="成绩已删除",
    )


@router.delete("/batches/{batch_id}/candidates", summary="清空成绩名单")
async def clear_candidates(batch_id: int, _admin=Depends(write_guard)):
    data = await service.admin_clear_candidates(batch_id)
    message = f"已清空 {data['deleted']} 条"
    if data["skipped"]:
        message += f"，{data['skipped']} 条因已有换证订单保留"
    return success(data=data, message=message)


@router.get("/queries", summary="查询审计")
async def queries(
    batch_id: int | None = Query(None, ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=2000),
    _admin=Depends(read_guard),
):
    return success(
        data=await service.admin_queries(
            batch_id, page=page, page_size=page_size
        )
    )


@router.get("/batches/{batch_id}/export", summary="导出名单与订单")
async def export(batch_id: int, _admin=Depends(read_guard)):
    content = await service.admin_export(batch_id)
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="cert_exchange_{batch_id}.xlsx"'
        },
    )


@router.post("/qr", summary="上传咨询二维码")
async def upload_qr(file: UploadFile = File(...), _admin=Depends(write_guard)):
    result = await UploadService.save_file(file, sub_dir="cert-attachments")
    return success(data=result)


@router.post("/cover", summary="上传入口封面")
async def upload_cover(file: UploadFile = File(...), _admin=Depends(write_guard)):
    """活动子 tab 入口卡封面（1404×640）；独立于通用 /admin/upload，避免要求 content:write。"""
    result = await UploadService.save_file(file, sub_dir="cert-attachments")
    return success(data=result)
