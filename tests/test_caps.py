from __future__ import annotations

import pytest

from agent_pay_guard import PayGuard, SpendCapExceeded


def test_max_per_action_blocks_before_execution(guard: PayGuard) -> None:
    calls = {"n": 0}

    def payout() -> dict[str, bool]:
        calls["n"] += 1
        return {"ok": True}

    with pytest.raises(SpendCapExceeded) as exc:
        guard.execute(
            action_type="payout",
            target_id="acct_1",
            amount_cents=50_001,
            intent_key="payout-1",
            fn=payout,
        )
    assert exc.value.cap_name == "max_per_action_cents"
    assert calls["n"] == 0
    assert guard.receipts()[-1].policy_decision == "BLOCKED"


def test_max_per_run_blocks_cumulative_spend(guard: PayGuard) -> None:
    guard.execute(
        action_type="refund",
        target_id="ch_a",
        amount_cents=12_000,
        intent_key="a",
        fn=lambda: {"ok": 1},
    )
    with pytest.raises(SpendCapExceeded) as exc:
        guard.execute(
            action_type="refund",
            target_id="ch_b",
            amount_cents=9_000,
            intent_key="b",
            fn=lambda: {"ok": 2},
        )
    assert exc.value.cap_name == "max_per_run_cents"
    assert exc.value.consumed_cents == 12_000


def test_max_daily_blocks_across_runs(tmp_path) -> None:
    from agent_pay_guard import SpendPolicy

    db = tmp_path / "daily.sqlite"
    policy = SpendPolicy(max_daily_cents=10_000, max_per_run_cents=10_000)
    first = PayGuard(db_path=db, hmac_secret="test-hmac-secret", policy=policy, run_id="run-1")
    second = PayGuard(db_path=db, hmac_secret="test-hmac-secret", policy=policy, run_id="run-2")
    try:
        first.execute(
            action_type="refund",
            target_id="ch_1",
            amount_cents=7_000,
            intent_key="d1",
            fn=lambda: {"ok": True},
        )
        with pytest.raises(SpendCapExceeded) as exc:
            second.execute(
                action_type="refund",
                target_id="ch_2",
                amount_cents=4_000,
                intent_key="d2",
                fn=lambda: {"ok": True},
            )
        assert exc.value.cap_name == "max_daily_cents"
    finally:
        first.close()
        second.close()


def test_blocked_action_does_not_consume_budget(guard: PayGuard) -> None:
    with pytest.raises(SpendCapExceeded):
        guard.execute(
            action_type="payout",
            target_id="acct_x",
            amount_cents=80_000,
            intent_key="too-big",
            fn=lambda: {"ok": True},
        )
    result = guard.execute(
        action_type="refund",
        target_id="ch_ok",
        amount_cents=5_000,
        intent_key="ok",
        fn=lambda: {"ok": True},
    )
    assert result == {"ok": True}


def test_amount_must_be_integer_cents(guard: PayGuard) -> None:
    with pytest.raises(TypeError):
        guard.execute(
            action_type="refund",
            target_id="ch_1",
            amount_cents=10.5,  # type: ignore[arg-type]
            intent_key="x",
            fn=lambda: None,
        )
