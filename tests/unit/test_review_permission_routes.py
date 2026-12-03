"""认证审核路由的权限/二次认证组合契约。

信息审核（``*:info_review``）与流水审核（``*:payment_review``）必须互相
隔离；所有会动到资金的动作都要求流水审核 + 管理员二次认证；纯信息拒绝
只生成 ``requested`` 退款，不得要求密码。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.main import app
from app.port.exceptions import ForbiddenException


def _route(method: str, path: str):
    return next(
        route
        for route in app.routes
        if path == getattr(route, "path", None)
        and method in (getattr(route, "methods", None) or set())
    )


def _dependencies(method: str, path: str) -> tuple[set[str], set[str]]:
    """返回 (依赖函数名, 闭包中的权限字面量)。"""

    names: set[str] = set()
    permissions: set[str] = set()
    for dependency in _route(method, path).dependant.dependencies:
        call = dependency.call
        names.add(getattr(call, "__name__", ""))
        for cell in getattr(call, "__closure__", None) or ():
            try:
                value = cell.cell_contents
            except ValueError:
                continue
            if isinstance(value, str) and ":" in value:
                permissions.add(value)
    return names, permissions


def test_nisp_refund_confirm_requires_payment_review_and_reauth() -> None:
    names, permissions = _dependencies("POST", "/admin/nisp/refunds/{refund_id}/confirm")
    assert "nisp:payment_review" in permissions
    assert "require_reauthenticated_admin" in names


def test_h3c_refund_confirm_and_legacy_reject_require_payment_review() -> None:
    names, permissions = _dependencies("POST", "/admin/cert-products/h3c/refunds/{refund_id}/confirm")
    assert "h3c:payment_review" in permissions
    assert "require_reauthenticated_admin" in names

    names, permissions = _dependencies(
        "POST", "/admin/cert-products/h3c/registrations/{registration_id}/reject-refund"
    )
    assert {"h3c:info_review", "h3c:payment_review"} <= permissions
    assert "require_reauthenticated_admin" in names


def test_renshe_refund_decision_requires_payment_review_and_reauth() -> None:
    names, permissions = _dependencies(
        "POST", "/admin/cert-products/renshe/refunds/{refund_id}/decision"
    )
    assert "renshe:payment_review" in permissions
    assert "renshe:info_review" not in permissions
    assert "require_reauthenticated_admin" in names


def test_info_side_reject_requires_reauth_but_not_payment_review() -> None:
    for method, path, permission in (
        ("POST", "/admin/cert-products/h3c/registrations/{registration_id}/reject", "h3c:info_review"),
        ("POST", "/admin/nisp/registrations/{registration_id}/reject", "nisp:info_review"),
    ):
        names, permissions = _dependencies(method, path)
        assert permission in permissions, path
        assert "require_reauthenticated_admin" in names, path
        # 信息审核员不得顺带拿到流水审核权限。
        assert not any(item.endswith(":payment_review") for item in permissions), path


def test_vendor_guards_are_not_shared_between_certifications() -> None:
    _, h3c_permissions = _dependencies(
        "POST", "/admin/cert-products/h3c/refunds/{refund_id}/confirm"
    )
    _, nisp_permissions = _dependencies(
        "POST", "/admin/nisp/refunds/{refund_id}/confirm"
    )
    assert "nisp:payment_review" not in h3c_permissions
    assert "h3c:payment_review" not in nisp_permissions


def test_h3c_and_nisp_refund_reject_require_payment_review_and_reauth() -> None:
    for path, permission in (
        ("/admin/cert-products/h3c/refunds/{refund_id}/reject", "h3c:payment_review"),
        ("/admin/nisp/refunds/{refund_id}/reject", "nisp:payment_review"),
    ):
        names, permissions = _dependencies("POST", path)
        assert permission in permissions, path
        assert "require_reauthenticated_admin" in names, path
        assert not any(item.endswith(":info_review") for item in permissions), path


@pytest.mark.asyncio
async def test_cert_product_list_is_vendor_scoped_for_info_reviewers(monkeypatch) -> None:
    from app.api.admin import cert_products
    from app.schemas.common import PaginatedData

    class _Service:
        async def list_products(self, *_args):
            return PaginatedData(items=[], total=0, page=1, page_size=20)

    monkeypatch.setattr(cert_products, "AdminCertProductService", _Service)
    admin = SimpleNamespace(id=1, role="cert_admin", permissions=["h3c:info_review"])

    with pytest.raises(ForbiddenException):
        await cert_products.list_products(
            type="nisp", keyword=None, page=1, page_size=20, _admin=admin
        )
    with pytest.raises(ForbiddenException):
        await cert_products.list_products(
            type=None, keyword=None, page=1, page_size=20, _admin=admin
        )

    result = await cert_products.list_products(
        type="h3c", keyword=None, page=1, page_size=20, _admin=admin
    )
    assert result.code == 0
