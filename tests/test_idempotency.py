from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from agent_pay_guard import DuplicateActionBlocked, PayGuard, SpendPolicy
from agent_pay_guard.hashing import idempotency_key


def test_idempotency_key_is_deterministic() -> None:
    kwargs = dict(
        action_type="refund",
        target_id="ch_1",
        amount_cents=4500,
        currency="USD",
        intent_key="ticket-1",
    )
    assert idempotency_key(**kwargs) == idempotency_key(**kwargs)
    other = dict(kwargs)
    other["amount_cents"] = 4501
    assert idempotency_key(**kwargs) != idempotency_key(**other)


def test_retry_returns_cached_result_without_second_call(guard: PayGuard) -> None:
    calls = {"n": 0}

    def refund() -> dict[str, str]:
        calls["n"] += 1
        return {"id": "re_1", "status": "succeeded"}

    first = guard.execute(
        action_type="refund",
        target_id="ch_1",
        amount_cents=4500,
        intent_key="ticket-1",
        fn=refund,
        tool_name="stripe.refund",
        inputs={"charge_id": "ch_1", "amount_cents": 4500},
    )
    second = guard.execute(
        action_type="refund",
        target_id="ch_1",
        amount_cents=4500,
        intent_key="ticket-1",
        fn=refund,
        tool_name="stripe.refund",
        inputs={"charge_id": "ch_1", "amount_cents": 4500},
    )
    assert first == second == {"id": "re_1", "status": "succeeded"}
    assert calls["n"] == 1
    decisions = [r.policy_decision for r in guard.receipts()]
    assert decisions == ["ALLOW", "DEDUPLICATED"]


def test_duplicate_policy_raise(tmp_path) -> None:
    guard = PayGuard(
        db_path=tmp_path / "raise.sqlite",
        hmac_secret="test-hmac-secret",
        policy=SpendPolicy(max_per_run_cents=20_000),
        duplicate_policy="raise",
        run_id="run-raise",
    )
    try:
        guard.execute(
            action_type="refund",
            target_id="ch_9",
            amount_cents=1000,
            intent_key="t",
            fn=lambda: {"ok": True},
        )
        with pytest.raises(DuplicateActionBlocked) as exc:
            guard.execute(
                action_type="refund",
                target_id="ch_9",
                amount_cents=1000,
                intent_key="t",
                fn=lambda: {"ok": False},
            )
        assert exc.value.cached_result == {"ok": True}
    finally:
        guard.close()


def test_timeout_then_retry_uses_same_downstream_key(guard: PayGuard) -> None:
    seen: list[str] = []
    state = {"processed": False}

    def flaky(idempotency_key: str) -> dict[str, str]:
        seen.append(idempotency_key)
        if not state["processed"]:
            state["processed"] = True
            raise TimeoutError("stripe timeout after processing")
        return {"id": "re_timeout", "status": "succeeded"}

    with pytest.raises(TimeoutError):
        guard.execute(
            action_type="refund",
            target_id="ch_timeout",
            amount_cents=2000,
            intent_key="ticket-timeout",
            fn=flaky,
        )
    result = guard.execute(
        action_type="refund",
        target_id="ch_timeout",
        amount_cents=2000,
        intent_key="ticket-timeout",
        fn=flaky,
    )
    assert result["id"] == "re_timeout"
    assert len(seen) == 2
    assert seen[0] == seen[1]


def test_concurrent_retries_execute_once(guard: PayGuard) -> None:
    calls = {"n": 0}
    lock = threading.Lock()

    def refund() -> dict[str, int]:
        with lock:
            calls["n"] += 1
        time.sleep(0.05)
        return {"n": calls["n"]}

    def invoke(_: int) -> dict[str, int]:
        return guard.execute(
            action_type="charge",
            target_id="cus_1",
            amount_cents=1500,
            intent_key="order-77",
            fn=refund,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(invoke, range(8)))

    assert calls["n"] == 1
    assert all(item == {"n": 1} for item in results)


def test_different_intent_keys_are_independent(guard: PayGuard) -> None:
    calls = {"n": 0}

    def refund() -> dict[str, int]:
        calls["n"] += 1
        return {"n": calls["n"]}

    guard.execute(
        action_type="refund",
        target_id="ch_1",
        amount_cents=1000,
        intent_key="a",
        fn=refund,
    )
    guard.execute(
        action_type="refund",
        target_id="ch_1",
        amount_cents=1000,
        intent_key="b",
        fn=refund,
    )
    assert calls["n"] == 2
