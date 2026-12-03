"""Vendor-level information/payment review helpers."""

from app.policy.permissions import admin_has_permission
from app.port.exceptions import ForbiddenException

VENDORS = ("h3c", "nisp", "renshe", "sangfor")
INFO = {vendor: f"{vendor}:info_review" for vendor in VENDORS}
PAYMENT = {vendor: f"{vendor}:payment_review" for vendor in VENDORS}


def info_vendors(admin) -> set[str]:
    return {
        vendor
        for vendor, permission in INFO.items()
        if admin_has_permission(admin, permission)
    }


def payment_vendors(admin) -> set[str]:
    return {
        vendor
        for vendor, permission in PAYMENT.items()
        if admin_has_permission(admin, permission)
    }


def require_info_review(admin, vendor: str) -> None:
    if not admin_has_permission(admin, INFO[vendor]):
        raise ForbiddenException(f"缺少权限: {INFO[vendor]}")


def require_payment_review(admin, vendor: str) -> None:
    if not admin_has_permission(admin, PAYMENT[vendor]):
        raise ForbiddenException(f"缺少权限: {PAYMENT[vendor]}")


def require_payment_review_for_order(admin, vendor: str | None) -> None:
    if vendor is None:
        if getattr(admin, "role", None) != "super_admin":
            raise ForbiddenException("非认证订单仅超级管理员可处理")
        return
    require_payment_review(admin, vendor)
