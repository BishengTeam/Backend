from types import SimpleNamespace

import pytest

from app.services.order_vendor import resolve_order_vendor


class FakeDb:
    def __init__(self, *, gets=None, scalars=None):
        self.gets = gets or {}
        self.scalars = list(scalars or [])

    async def get(self, model, _identifier):
        return self.gets.get(model.__name__)

    async def scalar(self, _statement):
        return self.scalars.pop(0) if self.scalars else None


@pytest.mark.asyncio
async def test_resolves_renshe_legacy_and_multi_project_orders():
    from app.domain.plan.src.index import Plan
    from app.domain.renshe.src.index import RensheApplication, RensheBatchProject
    from app.models.cert_product import CertProduct

    order = SimpleNamespace(application_id=7, extra_data={})
    legacy = FakeDb(
        gets={
            "RensheApplication": SimpleNamespace(plan_id=10, batch_project_id=None),
            "Plan": SimpleNamespace(product_type="RS-ZY"),
            "CertProduct": SimpleNamespace(type="renshe"),
        },
        scalars=[SimpleNamespace(type="renshe")],
    )
    assert await resolve_order_vendor(legacy, order) == "renshe"

    multi = FakeDb(
        gets={
            "RensheApplication": SimpleNamespace(plan_id=10, batch_project_id=3),
            "Plan": SimpleNamespace(product_type=None),
            "RensheBatchProject": SimpleNamespace(product_id=4),
            "CertProduct": SimpleNamespace(type="renshe"),
        },
    )
    assert await resolve_order_vendor(multi, order) == "renshe"


@pytest.mark.asyncio
async def test_resolves_vendor_order_kinds_and_non_certification():
    h3c = FakeDb(scalars=[1])
    nisp = FakeDb(scalars=[None, 1])
    sangfor = FakeDb(
        scalars=[None, None],
    )
    plain = FakeDb(scalars=[None, None])
    assert await resolve_order_vendor(h3c, SimpleNamespace(application_id=None, id=1, extra_data={})) == "h3c"
    assert await resolve_order_vendor(nisp, SimpleNamespace(application_id=None, id=2, extra_data={})) == "nisp"
    assert await resolve_order_vendor(
        sangfor,
        SimpleNamespace(application_id=None, id=3, extra_data={"business_type": "sangfor"}),
    ) == "sangfor"
    assert await resolve_order_vendor(
        plain,
        SimpleNamespace(application_id=None, id=4, extra_data={}),
    ) is None
