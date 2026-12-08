"""Resolve the certification vendor that owns an order."""

from sqlalchemy import select


async def resolve_order_vendor(db, order) -> str | None:
    if order is None:
        return None
    if order.application_id:
        from app.domain.plan.src.index import Plan
        from app.domain.renshe.src.index import RensheApplication, RensheBatchProject
        from app.models.cert_product import CertProduct

        application = await db.get(RensheApplication, order.application_id)
        if application is None:
            return None
        plan = await db.get(Plan, application.plan_id)
        if plan is not None and plan.product_type:
            product = await db.scalar(
                select(CertProduct).where(CertProduct.code == plan.product_type)
            )
            return product.type if product else None
        project = await db.get(RensheBatchProject, application.batch_project_id)
        product = await db.get(CertProduct, project.product_id) if project else None
        return product.type if product else None

    from app.domain.h3c.src.index import H3cRegistration
    from app.domain.nisp.src.index import NispRegistration

    if await db.scalar(
        select(H3cRegistration.id)
        .where(H3cRegistration.order_id == order.id)
        .limit(1)
    ):
        return "h3c"
    if await db.scalar(
        select(NispRegistration.id)
        .where(NispRegistration.order_id == order.id)
        .limit(1)
    ):
        return "nisp"
    if (order.extra_data or {}).get("business_type") == "sangfor":
        return "sangfor"
    # 换证订单按批次绑定的认证产品归属厂商；历史订单/未绑定批次回退深信服
    # （SCSA-T 业务），否则会落到“非认证订单仅超级管理员可处理”。
    if (order.extra_data or {}).get("business_type") == "cert_exchange":
        extra = order.extra_data or {}
        vendor = extra.get("vendor")
        if vendor:
            return vendor
        batch_id = extra.get("batch_id")
        if batch_id:
            from app.models.cert_exchange import CertExchangeBatch
            from app.models.cert_product import CertProduct

            batch = await db.get(CertExchangeBatch, int(batch_id))
            product = (
                await db.get(CertProduct, batch.cert_product_id)
                if batch is not None and batch.cert_product_id
                else None
            )
            if product is not None:
                return product.type
        return "sangfor"
    return None
