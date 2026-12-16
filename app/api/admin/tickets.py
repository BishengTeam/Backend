from fastapi import APIRouter, Depends, Path, Query

from app.middleware.auth import require_normal_admin, require_permission
from app.policy.permissions import admin_has_permission
from app.schemas.admin_ticket import (
    AdminTicketAssignee,
    AdminTicketBatchStatusResult,
    AdminTicketBatchStatusUpdate,
    AdminTicketFilter,
    AdminTicketListItem,
    AdminTicketUpdate,
)
from app.schemas.common import APIResponse, PaginatedData, success
from app.services.admin_ticket import AdminTicketService

router = APIRouter(prefix="/tickets", tags=["管理后台-工单管理"])


def _can_manage_tickets(admin) -> bool:
    return admin_has_permission(admin, "user:list")


@router.get("",
    response_model=APIResponse[PaginatedData[AdminTicketListItem]],
    summary="工单列表",
    description="""
管理后台 **工单管理** 页面使用。

**页面路径**: `/admin/tickets`

**使用场景**: 页面加载时获取工单列表，支持按状态筛选和分页

**查询参数**:
- `status`: 按状态筛选
- `page`: 页码
- `page_size`: 每页数量

**响应**: 分页工单数据（含处理人）

**认证**: 需 `user:list` 权限
    """,
)
async def list_tickets(
    status: str | None = Query(None, description="按状态筛选"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=2000, description="每页数量"),
    _admin=Depends(require_permission("user:list")),
) -> APIResponse[PaginatedData[AdminTicketListItem]]:
    filters = AdminTicketFilter(status=status) if status else None
    result = await AdminTicketService().list_tickets(filters, page, page_size)
    return success(data=result)


@router.post("/batch-status",
    response_model=APIResponse[AdminTicketBatchStatusResult],
    summary="批量更新工单状态",
    description="""
管理后台 **工单管理** 页面使用。

**页面路径**: `/admin/tickets`

**使用场景**: 勾选当前页多条工单后批量标记「处理中 / 已解决」

**请求体**:
- `ids`: 工单 ID 列表（1-200 条，空列表返回 422）
- `status`: `waiting_manual` / `processing` / `resolved`

**响应**: `{updated, skipped}`；不存在或已是目标状态的记录计入 skipped，不报错

**认证**: 需 `user:list` 权限
    """,
)
async def batch_update_ticket_status(
    body: AdminTicketBatchStatusUpdate,
    _admin=Depends(require_permission("user:list")),
) -> APIResponse[AdminTicketBatchStatusResult]:
    result = await AdminTicketService().batch_update_status(body.ids, body.status)
    return success(
        data=result,
        message=f"已更新 {result.updated} 条，跳过 {result.skipped} 条",
    )


@router.get("/mine",
    response_model=APIResponse[PaginatedData[AdminTicketListItem]],
    summary="我负责的工单",
    description="""
管理后台 **我的反馈** 页面使用。

**页面路径**: `/admin/my-feedback`

**使用场景**: 任何管理员（含没有 `user:list` 权限的题目上传人）查看分配给自己的工单。

**认证**: 已登录管理员；只返回 `assigned_admin_id` 为当前管理员的工单
    """,
)
async def list_my_tickets(
    status: str | None = Query(None, description="按状态筛选"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=200, description="每页数量"),
    admin=Depends(require_normal_admin),
) -> APIResponse[PaginatedData[AdminTicketListItem]]:
    filters = AdminTicketFilter(status=status) if status else None
    result = await AdminTicketService().list_tickets(
        filters, page, page_size, assigned_admin_id=admin.id
    )
    return success(data=result)


@router.get("/assignees",
    response_model=APIResponse[list[AdminTicketAssignee]],
    summary="可指派处理人",
    description="""
管理后台 **工单管理** 页面改派弹窗使用。

**响应**: 启用中的管理员列表（ID、显示名、角色）

**认证**: 需 `user:list` 权限
    """,
)
async def list_ticket_assignees(
    _admin=Depends(require_permission("user:list")),
) -> APIResponse[list[AdminTicketAssignee]]:
    result = await AdminTicketService().list_assignees()
    return success(data=result)


@router.get("/{ticket_id}",
    response_model=APIResponse[AdminTicketListItem],
    summary="工单详情",
    description="""
管理后台 **工单管理** / **我的反馈** 页面使用。

**使用场景**: 从站内通知直达某个工单。

**认证**: 有 `user:list` 权限可看任意工单；其他管理员只能看分配给自己的工单
    """,
)
async def get_ticket(
    ticket_id: int = Path(..., ge=1),
    admin=Depends(require_normal_admin),
) -> APIResponse[AdminTicketListItem]:
    result = await AdminTicketService().get_ticket(
        ticket_id,
        actor_admin_id=admin.id,
        can_manage=_can_manage_tickets(admin),
    )
    return success(data=result)


@router.put("/{ticket_id}",
    response_model=APIResponse[AdminTicketListItem],
    summary="处理工单",
    description="""
管理后台 **工单管理** 页面使用。

**页面路径**: `/admin/tickets`

**使用场景**: 管理员处理工单，更新状态或改派处理人

**请求体**:
- `status`: 工单状态
- `assigned_admin_id`: 处理人管理员 ID；显式传 `null` 表示改为未分配
- `teacher_id`: 历史字段，保留兼容

**响应**: 更新后的工单（含处理人显示名）

**认证**: 改派与查看全部工单需 `user:list` 权限；其他管理员只能更新分配给自己的工单且不能改派
    """,
)
async def update_ticket(
    body: AdminTicketUpdate,
    ticket_id: int = Path(..., ge=1),
    admin=Depends(require_normal_admin),
) -> APIResponse[AdminTicketListItem]:
    result = await AdminTicketService().update_ticket(
        ticket_id,
        body,
        actor_admin_id=admin.id,
        can_manage=_can_manage_tickets(admin),
    )
    return success(data=result)
