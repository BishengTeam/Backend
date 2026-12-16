from fastapi import APIRouter, Depends, Path, Query

from app.middleware.auth import require_normal_admin
from app.schemas.admin_notification import (
    AdminNotificationItem,
    AdminNotificationReadAllResult,
    AdminNotificationUnreadCount,
)
from app.schemas.common import APIResponse, PaginatedData, success
from app.services.admin_notification import AdminNotificationService

router = APIRouter(prefix="/notifications", tags=["管理后台-站内通知"])


@router.get("",
    response_model=APIResponse[PaginatedData[AdminNotificationItem]],
    summary="我的站内通知",
    description="""
管理后台顶栏通知铃铛使用。

**使用场景**: 被指派为工单处理人后，在这里看到未读提醒；点击后跳转到对应工单。

**查询参数**:
- `unread_only`: 只看未读
- `page` / `page_size`: 分页

**认证**: 已登录管理员；只返回当前管理员自己的通知
    """,
)
async def list_notifications(
    unread_only: bool = Query(False, description="只看未读"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    admin=Depends(require_normal_admin),
) -> APIResponse[PaginatedData[AdminNotificationItem]]:
    result = await AdminNotificationService().list_notifications(
        admin.id, unread_only=unread_only, page=page, page_size=page_size
    )
    return success(data=result)


@router.get("/unread-count",
    response_model=APIResponse[AdminNotificationUnreadCount],
    summary="未读通知数",
    description="""
管理后台顶栏通知铃铛的未读角标使用。

**认证**: 已登录管理员
    """,
)
async def unread_notification_count(
    admin=Depends(require_normal_admin),
) -> APIResponse[AdminNotificationUnreadCount]:
    count = await AdminNotificationService().unread_count(admin.id)
    return success(data=AdminNotificationUnreadCount(count=count))


@router.post("/read-all",
    response_model=APIResponse[AdminNotificationReadAllResult],
    summary="全部标为已读",
    description="""
管理后台顶栏通知铃铛使用。

**响应**: `{updated}`，本次实际标记为已读的条数

**认证**: 仅操作当前管理员自己的通知
    """,
)
async def read_all_notifications(
    admin=Depends(require_normal_admin),
) -> APIResponse[AdminNotificationReadAllResult]:
    updated = await AdminNotificationService().mark_all_read(admin.id)
    return success(data=AdminNotificationReadAllResult(updated=updated))


@router.post("/{notification_id}/read",
    response_model=APIResponse[AdminNotificationItem],
    summary="标记通知已读",
    description="""
管理后台顶栏通知铃铛使用。

**路径参数**:
- `notification_id`: 通知 ID

**认证**: 只能操作当前管理员自己的通知；不存在或不属于自己返回 404
    """,
)
async def read_notification(
    notification_id: int = Path(..., ge=1),
    admin=Depends(require_normal_admin),
) -> APIResponse[AdminNotificationItem]:
    result = await AdminNotificationService().mark_read(admin.id, notification_id)
    return success(data=result)
