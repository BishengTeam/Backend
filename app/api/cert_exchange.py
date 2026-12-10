"""小程序 · AI 安全竞赛换证中心。"""

from fastapi import APIRouter, Depends, Query, Request

from app.middleware.auth import get_current_user
from app.middleware.client_ip import trusted_client_ip
from app.middleware.rate_limit import cert_exchange_user_key, limiter
from app.schemas.cert_exchange import OrderInput, QueryInput
from app.schemas.common import success
from app.services.cert_exchange import CertExchangeService

router = APIRouter(prefix="/cert-exchange", tags=["换证中心"])
service = CertExchangeService()


@router.get("/batches/current", summary="当前开放的换证批次")
async def current_batch(competition_id: int | None = Query(None, ge=1)):
    """无开放批次时返回 ``data: null``，客户端据此隐藏活动专区入口。

    带 ``competition_id`` 时返回该竞赛绑定的最近一个批次（不校验开放状态），
    供竞赛详情页「我要换证」在未配置外链时跳转。
    """

    return success(data=await service.current_batch(competition_id))


@router.get("/batches/{batch_id}", summary="换证批次详情")
async def batch_detail(batch_id: int):
    return success(data=await service.get_batch(batch_id))


@router.post("/query", summary="按姓名与手机号查询成绩")
@limiter.limit(
    "5/10 minutes",
    key_func=cert_exchange_user_key,
    error_message="查询过于频繁，请稍后再试",
)
@limiter.limit(
    "20/day",
    key_func=cert_exchange_user_key,
    error_message="今日查询次数已达上限，请联系客服",
)
async def query(
    request: Request,
    body: QueryInput,
    user=Depends(get_current_user),
):
    payload = await service.query(
        user.id,
        body,
        ip=trusted_client_ip(request),
        user_agent=request.headers.get("user-agent", ""),
    )
    return success(data=payload)


@router.post("/orders", summary="达标后创建换证订单")
async def create_order(body: OrderInput, user=Depends(get_current_user)):
    return success(data=await service.create_order(user.id, body), message="换证订单已创建")
