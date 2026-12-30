from fastapi import APIRouter, Depends, Path, Query

from app.middleware.auth import require_permission
from app.schemas.common import APIResponse, PaginatedData, success
from app.services.classroom_platform_bank import ClassroomPlatformBankService


router = APIRouter(prefix="/classrooms/platform-bank", tags=["管理后台-课堂组卷平台题库"])


@router.get("/libraries", response_model=APIResponse, summary="课堂组卷可选平台题库")
async def list_platform_libraries(
    _admin=Depends(require_permission("classroom:manage")),
):
    return success(data=await ClassroomPlatformBankService().list_libraries())


@router.get(
    "/libraries/{library_id}/content-tree",
    response_model=APIResponse,
    summary="课堂组卷平台题库分类",
)
async def get_platform_library_tree(
    library_id: int = Path(..., ge=1),
    _admin=Depends(require_permission("classroom:manage")),
):
    return success(
        data=await ClassroomPlatformBankService().get_content_tree(library_id)
    )


@router.get("/questions", response_model=APIResponse, summary="课堂组卷可选平台题目")
async def list_platform_questions(
    library_id: int = Query(..., ge=1),
    module_id: int | None = Query(None, ge=1),
    knowledge_point_id: int | None = Query(None, ge=1),
    question_type: str | None = Query(None),
    keyword: str | None = Query(None, max_length=128),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=2000),
    _admin=Depends(require_permission("classroom:manage")),
):
    result = await ClassroomPlatformBankService().list_questions(
        library_id=library_id,
        module_id=module_id,
        knowledge_point_id=knowledge_point_id,
        question_type=question_type,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )
    return success(data=PaginatedData(**result))
