"""Deterministic keyed hashes used for equality checks without logging PII."""

import hashlib
import hmac

from app.port.config import settings


def identity_hash(id_card_number: str) -> str:
    normalized = id_card_number.strip().upper()
    key = settings.PII_HASH_KEY.encode("utf-8")
    return hmac.new(key, normalized.encode("utf-8"), hashlib.sha256).hexdigest()


def lookup_hash(namespace: str, value: str) -> str:
    """Keyed hash for audit rows that must not carry the raw lookup value.

    The namespace keeps the same name in two features from colliding, and the
    HMAC key means a leaked audit table cannot be reversed by dictionary.
    """

    normalized = value.strip().upper()
    key = settings.PII_HASH_KEY.encode("utf-8")
    payload = f"{namespace}:{normalized}".encode("utf-8")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()

