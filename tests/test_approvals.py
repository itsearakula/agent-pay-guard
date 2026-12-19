from __future__ import annotations

import pytest

from agent_pay_guard import ApprovalRejected, ApprovalRequired, PayGuard, SpendCapExceeded


def test_action_above_threshold_is_held(guard: PayGuard) -> None:
    calls = {"n": 0}

    def refund() -> dict[str, bool]:
        calls["n"] += 1
        return {"ok": True}

    with pytest.raises(ApprovalRequired) as exc:
        guard.execute(
            action_type="refund",
            target_id="ch_vip",
            amount_cents=50_000,
            intent_key="vip-1",
            fn=refund,
        )
    assert calls["n"] == 0
    assert exc.value.approval_token.startswith("appr_")
    pending = guard.pending()
    assert len(pending) == 1
    assert pending[0].status == "PENDING_APPROVAL"
    assert guard.receipts()[-1].policy_decision == "HELD"


def test_approve_then_execute(guard: PayGuard) -> None:
    calls = {"n": 0}

    def refund() -> dict[str, str]:
        calls["n"] += 1
        return {"id": "re_vip"}

    with pytest.raises(ApprovalRequired) as exc:
        guard.execute(
            action_type="refund",
            target_id="ch_vip",
            amount_cents=30_000,
            intent_key="vip-2",
            fn=refund,
        )
    # 30_000 is above the 25_000 threshold but the fixture run cap is 20_000,
    # so raise the run cap for this release path by using a dedicated amount
    # that still exceeds the threshold... 30_000 also exceeds max_per_run.
    # Use 26_000? Still above 20_000 run cap. Approval is independent of caps:
    # after approval, caps still apply. Drive a guard with a higher run cap.
    guard.approve(exc.value.approval_token, approver="alice")
    with pytest.raises(SpendCapExceeded):
        guard.execute(
            action_type="refund",
            target_id="ch_vip",
            amount_cents=30_000,
            intent_key="vip-2",
            fn=refund,
        )
    assert calls["n"] == 0


def test_approve_and_release_under_caps(tmp_path) -> None:
    from agent_pay_guard import SpendPolicy

    guard = PayGuard(
        db_path=tmp_path / "approve.sqlite",
        hmac_secret="test-hmac-secret",
        policy=SpendPolicy(
            max_per_action_cents=100_000,
            max_per_run_cents=100_000,
            approval_threshold_cents=25_000,
        ),
        run_id="approve-run",
    )
    calls = {"n": 0}

    def refund() -> dict[str, str]:
        calls["n"] += 1
        return {"id": "re_ok"}

    try:
        with pytest.raises(ApprovalRequired) as exc:
            guard.execute(
                action_type="refund",
                target_id="ch_vip",
                amount_cents=40_000,
                intent_key="vip-3",
                fn=refund,
            )
        record = guard.approve(exc.value.approval_token, approver="bob")
        assert record.status == "APPROVED"
        result = guard.execute(
            action_type="refund",
            target_id="ch_vip",
            amount_cents=40_000,
            intent_key="vip-3",
            fn=refund,
        )
        assert result == {"id": "re_ok"}
        assert calls["n"] == 1
        decisions = [r.policy_decision for r in guard.receipts()]
        assert decisions == ["HELD", "APPROVED", "ALLOW"]
        assert guard.verify_ledger().status == "VALID"
    finally:
        guard.close()


def test_reject_blocks_later_execution(guard: PayGuard) -> None:
    with pytest.raises(ApprovalRequired) as exc:
        guard.execute(
            action_type="refund",
            target_id="ch_vip",
            amount_cents=40_000,
            intent_key="vip-4",
            fn=lambda: {"id": "nope"},
        )
    guard.reject(exc.value.approval_token, approver="carol", reason="out of policy")
    with pytest.raises(ApprovalRejected) as rejected:
        guard.execute(
            action_type="refund",
            target_id="ch_vip",
            amount_cents=40_000,
            intent_key="vip-4",
            fn=lambda: {"id": "nope"},
        )
    assert rejected.value.reason == "out of policy"


def test_pending_hold_reserves_run_budget(tmp_path) -> None:
    from agent_pay_guard import SpendPolicy

    guard = PayGuard(
        db_path=tmp_path / "reserve.sqlite",
        hmac_secret="test-hmac-secret",
        policy=SpendPolicy(
            max_per_run_cents=50_000,
            approval_threshold_cents=25_000,
        ),
        run_id="reserve-run",
    )
    try:
        with pytest.raises(ApprovalRequired):
            guard.execute(
                action_type="refund",
                target_id="ch_vip",
                amount_cents=40_000,
                intent_key="hold",
                fn=lambda: {"ok": True},
            )
        with pytest.raises(SpendCapExceeded):
            guard.execute(
                action_type="refund",
                target_id="ch_small",
                amount_cents=15_000,
                intent_key="small",
                fn=lambda: {"ok": True},
            )
    finally:
        guard.close()
