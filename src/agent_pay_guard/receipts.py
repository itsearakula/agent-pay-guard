"""HMAC-SHA256 / SHA-256 hash-chained action receipts and integrity checking."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from agent_pay_guard.hashing import GENESIS_HASH, canonical_dumps, hmac_sha256_hex, sha256_hex
from agent_pay_guard.models import LedgerVerification, PolicyDecision, Receipt
from agent_pay_guard.store import LedgerStore


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def utc_today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def sign_receipt(receipt: Receipt, secret: str) -> Receipt:
    body = receipt.body()
    receipt.receipt_hash = sha256_hex(canonical_dumps(body))
    receipt.hmac = hmac_sha256_hex(secret, receipt.receipt_hash)
    return receipt


def build_receipt(
    *,
    store: LedgerStore,
    secret: str,
    agent_id: str,
    run_id: str,
    tool_name: str,
    action_type: str,
    target_id: str,
    amount_cents: int,
    currency: str,
    inputs_hash: str,
    policy_decision: PolicyDecision,
    idempotency_key: str,
    intent_key: str,
    detail: str = "",
) -> Receipt:
    previous = store.last_receipt_hash()
    receipt = Receipt(
        receipt_id=f"rcpt_{uuid.uuid4().hex}",
        timestamp=utc_now_iso(),
        agent_id=agent_id,
        run_id=run_id,
        tool_name=tool_name,
        action_type=action_type,
        target_id=target_id,
        amount_cents=amount_cents,
        currency=currency,
        inputs_hash=inputs_hash,
        policy_decision=policy_decision,
        idempotency_key=idempotency_key,
        previous_receipt_hash=previous or GENESIS_HASH,
        intent_key=intent_key,
        detail=detail,
    )
    return sign_receipt(receipt, secret)


def append_signed_receipt(store: LedgerStore, secret: str, **kwargs: Any) -> Receipt:
    receipt = build_receipt(store=store, secret=secret, **kwargs)
    store.append_receipt(receipt)
    return receipt


def verify_receipt_chain(receipts: list[Receipt], secret: str) -> LedgerVerification:
    if not receipts:
        return LedgerVerification(status="EMPTY", receipt_count=0)

    errors: list[str] = []
    expected_previous = GENESIS_HASH
    for index, receipt in enumerate(receipts, start=1):
        body = receipt.body()
        expected_hash = sha256_hex(canonical_dumps(body))
        expected_hmac = hmac_sha256_hex(secret, expected_hash)
        if receipt.previous_receipt_hash != expected_previous:
            errors.append(
                f"receipt #{index} ({receipt.receipt_id}): previous hash mismatch "
                f"(expected {expected_previous[:12]}…, got {receipt.previous_receipt_hash[:12]}…)"
            )
        if receipt.receipt_hash != expected_hash:
            errors.append(
                f"receipt #{index} ({receipt.receipt_id}): SHA-256 payload hash mismatch"
            )
        if receipt.hmac != expected_hmac:
            errors.append(
                f"receipt #{index} ({receipt.receipt_id}): HMAC-SHA256 signature mismatch"
            )
        expected_previous = receipt.receipt_hash or expected_hash

    status = "TAMPERED" if errors else "VALID"
    return LedgerVerification(status=status, receipt_count=len(receipts), errors=errors)


def verify_store(store: LedgerStore, secret: str) -> LedgerVerification:
    return verify_receipt_chain(store.list_receipts(), secret)
