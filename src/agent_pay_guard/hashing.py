"""Canonical hashing helpers used by the idempotency ledger and receipt chain."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any, Mapping


GENESIS_HASH = "0" * 64


def canonical_dumps(value: Any) -> str:
    """Serialize *value* to a stable JSON string (sorted keys, no whitespace)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


def sha256_hex(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def hmac_sha256_hex(secret: str | bytes, data: str | bytes) -> str:
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hmac.new(secret, data, hashlib.sha256).hexdigest()


def hash_mapping(payload: Mapping[str, Any]) -> str:
    return sha256_hex(canonical_dumps(dict(payload)))


def idempotency_key(
    *,
    action_type: str,
    target_id: str,
    amount_cents: int,
    currency: str,
    intent_key: str,
) -> str:
    """Deterministic SHA-256 key for a money-moving intent.

    Two calls that share ``(action_type, target_id, amount_cents, currency, intent_key)``
    always produce the same key, so timeout retries collide with the original attempt.
    """
    return hash_mapping(
        {
            "action_type": action_type,
            "target_id": target_id,
            "amount_cents": amount_cents,
            "currency": currency,
            "intent_key": intent_key,
        }
    )


def hash_inputs(inputs: Mapping[str, Any] | None) -> str:
    return hash_mapping(inputs or {})
