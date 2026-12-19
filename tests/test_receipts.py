from __future__ import annotations

import json

from agent_pay_guard import PayGuard
from agent_pay_guard.store import SQLiteStore


def _allow(guard: PayGuard, target: str, amount: int, intent: str) -> None:
    guard.execute(
        action_type="refund",
        target_id=target,
        amount_cents=amount,
        intent_key=intent,
        fn=lambda: {"id": f"re_{target}"},
        inputs={"target": target, "amount": amount},
    )


def test_verify_ledger_valid_chain(guard: PayGuard) -> None:
    _allow(guard, "ch_1", 1000, "a")
    _allow(guard, "ch_2", 2000, "b")
    result = guard.verify_ledger()
    assert result.status == "VALID"
    assert result.receipt_count == 2
    receipts = guard.receipts()
    assert receipts[0].previous_receipt_hash == "0" * 64
    assert receipts[1].previous_receipt_hash == receipts[0].receipt_hash
    assert receipts[0].hmac
    assert receipts[0].inputs_hash


def test_tamper_amount_is_detected(guard: PayGuard) -> None:
    _allow(guard, "ch_1", 1000, "a")
    store = guard.store
    assert isinstance(store, SQLiteStore)
    receipt = guard.receipts()[0].to_dict()
    receipt["amount_cents"] = 999_999
    store.tamper_receipt_payload(1, receipt)
    result = guard.verify_ledger()
    assert result.status == "TAMPERED"
    assert result.errors


def test_tamper_hmac_is_detected(guard: PayGuard) -> None:
    _allow(guard, "ch_1", 1000, "a")
    store = guard.store
    assert isinstance(store, SQLiteStore)
    receipt = guard.receipts()[0].to_dict()
    receipt["hmac"] = "0" * 64
    store.tamper_receipt_payload(1, receipt)
    result = guard.verify_ledger()
    assert result.status == "TAMPERED"


def test_broken_chain_link_is_detected(guard: PayGuard) -> None:
    _allow(guard, "ch_1", 1000, "a")
    _allow(guard, "ch_2", 2000, "b")
    store = guard.store
    assert isinstance(store, SQLiteStore)
    receipt = guard.receipts()[1].to_dict()
    receipt["previous_receipt_hash"] = "f" * 64
    store.tamper_receipt_payload(2, receipt)
    result = guard.verify_ledger()
    assert result.status == "TAMPERED"
    assert any("previous hash mismatch" in err for err in result.errors)


def test_empty_ledger_is_empty(guard: PayGuard) -> None:
    result = guard.verify_ledger()
    assert result.status == "EMPTY"
    assert result.ok


def test_receipt_payload_is_canonical_json(guard: PayGuard) -> None:
    _allow(guard, "ch_1", 1000, "a")
    payload = guard.receipts()[0].to_dict()
    encoded = json.dumps(payload, sort_keys=True)
    assert "policy_decision" in encoded
    assert payload["agent_id"] == "test-agent"
    assert payload["run_id"] == "test-run"
