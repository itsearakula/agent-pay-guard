#!/usr/bin/env python3
"""LangGraph payment node wrapped with agent-pay-guard.

LangGraph is optional. This file runs as a plain state-machine node so you can
see the contract without installing the framework. In a real graph:

    graph.add_node("refund", guarded_payment_node(guard, refund_node, action_type="refund"))
"""

from __future__ import annotations

from typing import Any

from agent_pay_guard import PayGuard, SpendPolicy
from agent_pay_guard.adapters.langgraph import guarded_payment_node


def refund_node(state: dict[str, Any]) -> dict[str, Any]:
    """Pretend to call Stripe. Receives the guard-issued idempotency key."""
    return {
        "refund_id": "re_langgraph_001",
        "charge_id": state["target_id"],
        "amount_cents": state["amount_cents"],
        "idempotency_key": state.get("idempotency_key"),
        "status": "succeeded",
    }


def main() -> None:
    guard = PayGuard(
        db_path=":memory:",
        hmac_secret="example-hmac-secret-not-for-production",
        policy=SpendPolicy(max_per_run_cents=20_000, approval_threshold_cents=25_000),
        agent_id="langgraph-refund-agent",
        run_id="lg-run-1",
    )
    node = guarded_payment_node(guard, refund_node, action_type="refund")
    state = {
        "target_id": "ch_demo_002",
        "amount_cents": 8_000,
        "intent_key": "ticket-1043",
        "currency": "USD",
    }
    first = node(state)
    retry = node(state)
    print("first node result:", first["payment_result"])
    print("retry node result:", retry["payment_result"])
    print("verify_ledger():", guard.verify_ledger().status)
    guard.close()


if __name__ == "__main__":
    main()
