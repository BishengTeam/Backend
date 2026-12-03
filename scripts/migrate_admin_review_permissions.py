#!/usr/bin/env python3
"""Migrate legacy certification review permissions to vendor info/payment grants."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.adapter.database import get_db_ctx  # noqa: E402
from app.domain.user.src.index import AdminUser  # noqa: E402
from app.policy.permissions import (  # noqa: E402
    LEGACY_PERMISSION_MAP,
    PAYMENT_REVIEW_GRANTS,
    PERMISSION_GRANTS,
    VENDORS,
)


def _parse_allowlist(value: str | None) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for entry in (value or "").split(","):
        entry = entry.strip()
        if not entry:
            continue
        username, _, vendors = entry.partition(":")
        selected = {vendor.strip() for vendor in vendors.split("+") if vendor.strip()}
        if "all" in selected:
            selected = set(VENDORS)
        if username and selected <= set(VENDORS):
            result[username] = selected
    return result


def migrate_permissions(
    permissions: list[str], *, allow_payment: set[str] | None = None
) -> list[str]:
    migrated: list[str] = []
    for value in permissions:
        if value in PERMISSION_GRANTS:
            candidates = [value]
        elif value in LEGACY_PERMISSION_MAP:
            candidates = list(LEGACY_PERMISSION_MAP[value])
        else:
            # Other module grants stay untouched.
            candidates = [value]
        for candidate in candidates:
            if candidate not in migrated:
                migrated.append(candidate)
    for vendor in sorted(allow_payment or ()):
        grant = f"{vendor}:payment_review"
        if grant in PAYMENT_REVIEW_GRANTS and grant not in migrated:
            migrated.append(grant)
    return migrated


async def run(*, apply: bool, out: str, allowlist: str | None) -> int:
    allow = _parse_allowlist(allowlist)
    report: list[dict] = []
    async with get_db_ctx() as db:
        admins = (await db.scalars(select(AdminUser).order_by(AdminUser.id))).all()
        for admin in admins:
            before = getattr(admin, "permissions", None)
            if before is None:
                continue
            after = migrate_permissions(list(before), allow_payment=allow.get(admin.username))
            if after == before:
                continue
            report.append(
                {
                    "id": admin.id,
                    "username": admin.username,
                    "before": list(before),
                    "after": after,
                }
            )
            if apply:
                admin.permissions = after
        if apply:
            await db.commit()
    Path(out).write_text(
        json.dumps(
            {"mode": "apply" if apply else "dry-run", "admins": report},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(
        f"{'applied' if apply else 'dry-run'}: {len(report)} admin(s); report={out}"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--out", default="admin_permission_migration_report.json")
    parser.add_argument(
        "--payment-allowlist",
        default="",
        help="username:all|h3c+nisp,...",
    )
    args = parser.parse_args()
    return asyncio.run(
        run(apply=args.apply, out=args.out, allowlist=args.payment_allowlist)
    )


if __name__ == "__main__":
    raise SystemExit(main())
