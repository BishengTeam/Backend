from scripts.migrate_admin_review_permissions import migrate_permissions


def test_legacy_certification_and_payment_permissions_are_split():
    before = ["cert:h3c", "h3c:refund", "offline:view", "points:manage"]
    assert migrate_permissions(before, allow_payment={"h3c"}) == [
        "h3c:info_review",
        "points:manage",
        "h3c:payment_review",
    ]
    assert migrate_permissions(["h3c:info_review", "h3c:payment_review"]) == [
        "h3c:info_review",
        "h3c:payment_review",
    ]


def test_payment_allowlist_can_target_all_or_named_vendors():
    assert migrate_permissions(["cert:nisp"], allow_payment={"h3c", "nisp"}) == [
        "nisp:info_review",
        "h3c:payment_review",
        "nisp:payment_review",
    ]
    assert migrate_permissions(["renshe:export"]) == ["renshe:info_review"]
