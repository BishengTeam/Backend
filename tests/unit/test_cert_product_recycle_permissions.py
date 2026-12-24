"""认证产品回收站按厂商写权限过滤，避免跨厂商恢复。"""

from types import SimpleNamespace

from app.api.admin import recycle_bin


def _admin(role="cert_admin"):
    return SimpleNamespace(role=role)


def test_cert_product_recycle_bin_is_visible_and_scoped_by_vendor_permission(monkeypatch):
    admin = _admin()
    monkeypatch.setattr(
        recycle_bin,
        "resolve_admin_permissions",
        lambda _: {"content:write", "renshe:info_review"},
    )
    assert "cert_product" in recycle_bin._visible_module_keys(admin)
    assert recycle_bin._visible_cert_product_types(admin) == {
        "h3c",
        "nisp",
        "sangfor",
        "renshe",
    }

    monkeypatch.setattr(recycle_bin, "resolve_admin_permissions", lambda _: {"content:write"})
    assert "cert_product" in recycle_bin._visible_module_keys(admin)
    assert recycle_bin._visible_cert_product_types(admin) == {"h3c", "nisp", "sangfor"}

    monkeypatch.setattr(
        recycle_bin, "resolve_admin_permissions", lambda _: {"renshe:info_review"}
    )
    assert "cert_product" in recycle_bin._visible_module_keys(admin)
    assert recycle_bin._visible_cert_product_types(admin) == {"renshe"}


def test_super_admin_sees_all_cert_product_types(monkeypatch):
    admin = _admin("super_admin")
    monkeypatch.setattr(recycle_bin, "resolve_admin_permissions", lambda _: {"*"})
    assert "cert_product" in recycle_bin._visible_module_keys(admin)
    assert recycle_bin._visible_cert_product_types(admin) is None
