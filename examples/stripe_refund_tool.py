#!/usr/bin/env python3
"""Drop-in Stripe refund tool wrapped with agent-pay-guard.

This example never talks to the real Stripe API and contains no credentials.
Swap ``FakeStripe.refund`` for ``stripe.Refund.create`` in production, and pass
the guard's idempotency key through to Stripe's ``idempotency_key`` argument.
"""

from __future__ import annotations

from typing import Any

from agent_pay_guard import PayGuard, SpendPolicy, pay_guard


class FakeStripe:
    """Minimal stand-in for stripe.Refund.create."""

    def __init__(self) -> None:
        self.refunds: list[dict[str, Any]] = []
        self._by_key: dict[str, dict[str, Any]] = {}

    def refund(
        self,
        *,
        charge_id: str,
        amount_cents: int,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        if idempotency_key and idempotency_key in self._by_key:
            return dict(self._by_key[idempotency_key], replayed=True)
        payload = {
            "id": f"re_example_{len(self.refunds) + 1:03d}",
            "charge": charge_id,
            "amount_cents": amount_cents,
            "status": "succeeded",
            "replayed": False,
        }
        self.refunds.append(payload)
        if idempotency_key:
            self._by_key[idempotency_key] = payload
        return payload


def main() -> None:
    stripe = FakeStripe()
    guard = PayGuard(
        db_path=":memory:",
        hmac_secret="example-hmac-secret-not-for-production",
        policy=SpendPolicy(
            max_per_action_cents=50_000,
            max_per_run_cents=20_000,
            max_daily_cents=100_000,
            approval_threshold_cents=25_000,
        ),
        agent_id="example-support-bot",
        run_id="example-run-1",
    )

    @pay_guard(
        action_type="refund",
        target_arg="charge_id",
        amount_arg="amount_cents",
        intent_arg="intent_key",
        guard=guard,
        tool_name="stripe.refund",
    )
    def refund_charge(
        charge_id: str,
        amount_cents: int,
        intent_key: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        return stripe.refund(
            charge_id=charge_id,
            amount_cents=amount_cents,
            idempotency_key=idempotency_key,
        )

    first = refund_charge("ch_demo_001", 4_500, "ticket-1042")
    replay = refund_charge("ch_demo_001", 4_500, "ticket-1042")
    print("first refund:", first)
    print("duplicate invocation cached:", replay)
    print("stripe refund count:", len(stripe.refunds))
    print("verify_ledger():", guard.verify_ledger().status)
    guard.close()


if __name__ == "__main__":
    main()
