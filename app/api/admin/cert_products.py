from fastapi import APIRouter, Depends, File, Path, Query, UploadFile

from app.middleware.auth import require_any_permission, require_permission
from app.middleware.auth import require_super_admin
from app.policy.permissions import INFO_REVIEW_GRANTS, admin_has_permission
from app.policy.review_scope import info_vendors
from app.schemas.admin_cert_product import (
    CertType,
    CertProductCreate,
    CertProductCatalogImportResponse,
    CertProductCatalogResponse,
    CertProductResponse,
    CertProductStats,
    CertProductUpdate,
)
from app.schemas.common import APIResponse, PaginatedData, success
from app.port.exceptions import BusinessException, ForbiddenException
from app.services.admin_cert_product import AdminCertProductService

router = APIRouter(prefix="/cert-products", tags=["管理后台-认证产品"])
MAX_PRICE_SHEET_BYTES = 10 * 1024 * 1024 + 1


@router.get(
    "/catalog",
    response_model=APIResponse[list[CertProductCatalogResponse]],
    summary="认证产品目录",
    description="""
管理后台 **认证产品** 选择框数据源。

**使用场景**: 新增认证产品时，从厂商价格表导入的受控目录中选取编码；
认证管理员只能从目录选择，超级管理员可解锁自由输入。

**查询参数**: `type` 按认证类型过滤（h3c / renshe / nisp / sangfor）

**响应**: 目录列表，`instantiated` 标记是否已创建为产品
    """,
)
async def list_catalog(
    type: CertType | None = Query(
        None, description="认证类型筛选：h3c / renshe / nisp / sangfor"
    ),
    _admin=Depends(require_permission("content:read")),
) -> APIResponse[list[CertProductCatalogResponse]]:
    """获取认证产品目录"""
    result = await AdminCertProductService().list_catalog(type)
    return success(data=result)


@router.post(
    "/catalog/import",
    response_model=APIResponse[CertProductCatalogImportResponse],
    summary="从 H3C 厂商价格表导入产品目录",
    description=(
        "仅超级管理员可上传厂商价格表 xlsx。系统会更新受控产品目录，"
        "并兼容保留原价/网院优惠券两档历史参考价；不会自动创建认证产品，"
        "不会修改已创建批次或订单金额。H3C 实际报名费用请在考试批次中设置。"
    ),
)
async def import_catalog(
    file: UploadFile = File(..., description="H3C 厂商价格表 xlsx"),
    _admin=Depends(require_permission("content:write")),
    _super_admin=Depends(require_super_admin),
) -> APIResponse[CertProductCatalogImportResponse]:
    filename = file.filename or "价格表.xlsx"
    if not filename.lower().endswith(".xlsx"):
        raise BusinessException("价格表仅支持 xlsx 文件")
    content = await file.read(MAX_PRICE_SHEET_BYTES)
    if len(content) >= MAX_PRICE_SHEET_BYTES:
        raise BusinessException("价格表不能超过 10MB")
    if not content:
        raise BusinessException("价格表文件为空")
    result = await AdminCertProductService().import_h3c_catalog(
        content=content,
        source=filename[-128:],
    )
    return success(data=result, message="产品目录及历史参考价已更新，H3C 报名费用请在考试批次中设置")


@router.get(
    "/stats",
    response_model=APIResponse[list[CertProductStats]],
    summary="认证产品聚合统计",
    description="""
管理后台 **认证产品** 页面使用。

**使用场景**: 页面顶部统计卡片，按认证类型（h3c/renshe/nisp/sangfor）分组展示产品数、活跃批次数、报名总数。

**响应**: 按 type 分组的统计列表
    """,
)
async def get_stats(
    _admin=Depends(require_permission("content:read")),
) -> APIResponse[list[CertProductStats]]:
    """获取认证产品聚合统计数据"""
    result = await AdminCertProductService().get_stats()
    return success(data=result)


@router.get(
    "",
    response_model=APIResponse[PaginatedData[CertProductResponse]],
    summary="认证产品列表",
    description="""
管理后台 **认证产品** 页面使用。

**使用场景**: 页面加载时获取认证产品列表，支持按类型筛选和关键词搜索。

**查询参数**:
- `type`: 认证类型筛选（h3c / renshe / nisp / sangfor）
- `keyword`: 按产品编码、英文名或中文名模糊搜索
- `page`: 页码，从 1 开始
- `page_size`: 每页条数，默认 20，最大 100

**响应**: 分页认证产品数据
    """,
)
async def list_products(
    type: CertType | None = Query(
        None, description="认证类型筛选：h3c / renshe / nisp / sangfor"
    ),
    keyword: str | None = Query(None, description="按编码/名称关键词模糊搜索"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=2000, description="每页数量"),
    _admin=Depends(require_any_permission("content:list", *INFO_REVIEW_GRANTS)),
) -> APIResponse[PaginatedData[CertProductResponse]]:
    """分页查询认证产品列表，支持按类型筛选和关键词搜索"""
    if not admin_has_permission(_admin, "content:list"):
        # 信息审核员只为批次维护读取本厂商产品，不能跨厂商或全量浏览。
        if type is None:
            raise ForbiddenException("认证审核员查询产品列表时必须指定认证类型")
        if type not in info_vendors(_admin):
            raise ForbiddenException("缺少该认证产品的查看权限")
    result = await AdminCertProductService().list_products(type, keyword, page, page_size)
    return success(data=result)


@router.post(
    "",
    response_model=APIResponse[CertProductResponse],
    summary="新增认证产品",
    description="""
管理后台 **认证产品** 页面使用。

**使用场景**: 新增/编辑弹窗提交，创建新的认证产品。

**请求体**: 认证类型、编码、名称、描述等。

**响应**: 新创建的认证产品详情
    """,
)
async def create_product(
    body: CertProductCreate,
    _admin=Depends(require_permission("content:write")),
) -> APIResponse[CertProductResponse]:
    """创建新认证产品"""
    result = await AdminCertProductService().create(body)
    return success(data=result)


@router.get(
    "/{code}",
    response_model=APIResponse[CertProductResponse],
    summary="认证产品详情",
    description="""
管理后台 **认证产品** 页面使用。

**使用场景**: 编辑弹窗加载时获取单个认证产品详情。

**路径参数**:
- `code`: 产品编码，如 H3CNE

**响应**: 认证产品详情
    """,
)
async def get_product(
    code: str = Path(..., description="产品编码"),
    _admin=Depends(require_permission("content:read")),
) -> APIResponse[CertProductResponse]:
    """获取指定编码的认证产品详情"""
    result = await AdminCertProductService().get_by_code(code)
    return success(data=result)


@router.put(
    "/{code}",
    response_model=APIResponse[CertProductResponse],
    summary="编辑认证产品",
    description="""
管理后台 **认证产品** 页面使用。

**使用场景**: 新增/编辑弹窗提交，更新已有认证产品信息。

**路径参数**:
- `code`: 产品编码

**请求体**: 要更新的字段

**响应**: 更新后的认证产品详情
    """,
)
async def update_product(
    body: CertProductUpdate,
    code: str = Path(..., description="产品编码"),
    _admin=Depends(require_permission("content:write")),
) -> APIResponse[CertProductResponse]:
    """更新指定编码的认证产品信息"""
    result = await AdminCertProductService().update(code, body)
    return success(data=result)


@router.delete(
    "/{code}",
    response_model=APIResponse,
    summary="下架认证产品",
    description="""
管理后台 **认证产品** 页面使用。

**使用场景**: 下架指定认证产品（仅停用，不进入回收站；删除请用 POST /{code}/delete）。

**路径参数**:
- `code`: 产品编码

**响应**: 操作结果消息
    """,
)
async def deactivate_product(
    code: str = Path(..., description="产品编码"),
    _admin=Depends(require_permission("content:write")),
):
    """下架指定认证产品（仅停用）"""
    await AdminCertProductService().deactivate(code)
    return success(message="认证产品已下架")


@router.post(
    "/{code}/delete",
    response_model=APIResponse,
    summary="删除认证产品（移入回收站）",
    description=(
        "将认证产品移入统一回收站，30 自然日内可恢复；"
        "已有批次、订单、报名、考试安排和项目配置历史保留，不做物理删除。"
    ),
)
async def delete_product(
    code: str = Path(..., description="产品编码"),
    _admin=Depends(require_permission("content:write")),
):
    """删除指定认证产品（进入回收站）"""
    await AdminCertProductService().delete(code)
    return success(message="认证产品已移入回收站，30 天内可恢复")
