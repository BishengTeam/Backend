from types import SimpleNamespace

import pytest

from app.policy.review_scope import (
    info_vendors,
    payment_vendors,
    require_info_review,
    require_payment_review_for_order,
)
from app.port.exceptions import ForbiddenException


def _admin(**kwargs):
    values = {"role": "cert_admin", "permissions": None}
    values.update(kwargs)
    return SimpleNamespace(**values)


def test_vendor_scope_sets_follow_independent_grants():
    admin = _admin(permissions=["h3c:info_review", "nisp:payment_review"])
    assert info_vendors(admin) == {"h3c"}
    assert payment_vendors(admin) == {"nisp"}
    require_info_review(admin, "h3c")
    with pytest.raises(ForbiddenException):
        require_info_review(admin, "nisp")


def test_non_certification_order_requires_super_admin():
    with pytest.raises(ForbiddenException, match="非认证订单"):
        require_payment_review_for_order(_admin(permissions=["h3c:payment_review"]), None)
    super_admin = SimpleNamespace(role="super_admin", permissions=None)
    require_payment_review_for_order(super_admin, None)


def test_vendor_grants_do_not_cross_vendors():
    h3c_reviewer = _admin(permissions=["h3c:info_review", "h3c:payment_review"])
    assert info_vendors(h3c_reviewer) == {"h3c"}
    assert payment_vendors(h3c_reviewer) == {"h3c"}
    with pytest.raises(ForbiddenException):
        require_info_review(h3c_reviewer, "nisp")
    with pytest.raises(ForbiddenException):
        require_info_review(h3c_reviewer, "renshe")


def test_renshe_audit_scopes_follow_independent_grants():
    from app.services.renshe_audit import audit_scopes_for_admin

    assert audit_scopes_for_admin(_admin(permissions=["renshe:info_review"])) == {"info"}
    assert audit_scopes_for_admin(_admin(permissions=["renshe:payment_review"])) == {"payment"}
    assert audit_scopes_for_admin(
        _admin(permissions=["renshe:info_review", "renshe:payment_review"])
    ) == {"info", "payment"}
    super_admin = SimpleNamespace(role="super_admin", permissions=None)
    assert audit_scopes_for_admin(super_admin) == {"info", "payment"}
