from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.schemas.offline_payment import ArrivalConfirmInput, ConfirmInput, SettingsInput, SubmissionInput


def test_settings_require_real_contact_even_if_optional_fields_omitted():
    with pytest.raises(ValidationError, match="联系方式"):
        SettingsInput(account_name="测试账户", bank_name="测试银行", account_number="6222000011112222", contact_name="测试管理员")


@pytest.mark.parametrize("amount", [1.2, "100", True, 0, -1, 2147483648])
def test_money_must_be_positive_integer_cents(amount):
    with pytest.raises(ValidationError):
        ConfirmInput(amount_cents=amount, bank_time=datetime.now(timezone.utc), bank_reference="flow",
            expected_version=1, request_key="test", note="实际到账")


def test_future_and_duplicate_materials_are_rejected():
    body = dict(payer="测试付款人", transfer_time=datetime.now(timezone.utc), amount_cents=100,
        material_ids=[1], expected_version=0, request_key="test")
    for change in [{"transfer_time": datetime.now(timezone.utc) + timedelta(hours=1)}, {"material_ids": [1, 1]},
                   {"material_ids": []}, {"material_ids": [1, 2, 3, 4]}, {"transfer_time": datetime.now()}]:
        with pytest.raises(ValidationError):
            SubmissionInput(**{**body, **change})


def test_finance_routes_require_separate_permissions_and_reauthentication():
    from app.api.offline_payment import admin_router
    from app.middleware.auth import (
        require_reauthenticated_admin,
        require_reauthenticated_super_admin,
        require_super_admin,
    )
    routes = {route.path: route for route in admin_router.routes}
    for suffix in ["confirm", "refund", "resolve"]:
        route = routes[f"/orders/{{order_id}}/offline-payment/{suffix}"]
        calls = [d.call for d in route.dependant.dependencies]
        names = {getattr(call, "__name__", "") for call in calls}
        assert "order_payment_admin" in names
        assert require_reauthenticated_admin in calls
    settings_routes = [
        route
        for route in admin_router.routes
        if route.path.endswith("offline-payment-settings")
    ]
    assert any(
        route.methods == {"GET"}
        and "require_super_admin"
        in {getattr(d.call, "__name__", "") for d in route.dependant.dependencies}
        for route in settings_routes
    )
    assert any(
        route.methods == {"PUT"}
        and require_reauthenticated_super_admin
        in [d.call for d in route.dependant.dependencies]
        for route in settings_routes
    )


def test_arrival_confirmation_accepts_finance_fields_without_legacy_bank_fields():
    body = ArrivalConfirmInput(
        amount_cents=100,
        expected_version=1,
        request_key="finance-confirm",
        note="确认到账",
        finance_booked=False,
    )
    assert body.finance_booked is False
    assert body.bookkeeping_time is None
    assert body.bookkeeping_material_ids == []
    assert body.bank_time is None and body.bank_reference is None

    full = ArrivalConfirmInput(
        amount_cents=100,
        expected_version=1,
        request_key="finance-confirm-full",
        note="确认到账",
        finance_booked=True,
        bookkeeping_time=datetime.now(timezone.utc),
        bookkeeping_material_ids=[1, 2, 3],
    )
    assert full.finance_booked is True
    assert len(full.bookkeeping_material_ids) == 3
    with pytest.raises(ValidationError):
        ArrivalConfirmInput(
            amount_cents=100,
            expected_version=1,
            request_key="too-many-proofs",
            note="确认到账",
            bookkeeping_material_ids=[1, 2, 3, 4],
        )


@pytest.mark.asyncio
async def test_arrival_confirm_audit_summary_records_finance_fields():
    from app.services.offline_payment import OfflinePaymentService

    class FakeDb:
        def __init__(self):
            self.added = []

        async def scalar(self, *_args, **_kwargs):
            return None

        def add(self, value):
            self.added.append(value)

    db = FakeDb()
    when = datetime.now(timezone.utc)
    data = ArrivalConfirmInput(
        amount_cents=100,
        expected_version=1,
        request_key="finance-summary",
        note="确认到账",
        finance_booked=True,
        bookkeeping_time=when,
        bookkeeping_material_ids=[3, 4],
    )
    audit = await OfflinePaymentService.command(
        db, SimpleNamespace(id=1, price=100), 9, "confirm", data
    )
    assert audit.summary["finance_booked"] is True
    assert datetime.fromisoformat(
        audit.summary["bookkeeping_time"].replace("Z", "+00:00")
    ) == when
    assert audit.summary["bookkeeping_material_ids"] == [3, 4]
