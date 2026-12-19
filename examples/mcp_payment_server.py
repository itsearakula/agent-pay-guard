#!/usr/bin/env python3
"""MCP payment tool handler wrapped with agent-pay-guard.

The MCP SDK is optional. This example shows the handler contract: an MCP server
receives an arguments mapping, and the guard enforces idempotency, caps, and
receipts before the payment API is called.

To mount on a real MCP server::

    handler = guarded_mcp_tool(guard, refund_handler, action_type="refund")
    # then register `handler` as the tool callback for ``refund_charge``.
"""

from __future__ import annotations

from typing import Any, Mapping

from agent_pay_guard import PayGuard, SpendPolicy
from agent_pay_guard.adapters.mcp import guarded_mcp_tool


def refund_handler(arguments: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": "re_mcp_001",
        "charge": arguments["target_id"],
        "amount_cents": arguments["amount_cents"],
        "idempotency_key": arguments.get("idempotency_key"),
        "status": "succeeded",
    }


def main() -> None:
    guard = PayGuard(
        db_path=":memory:",
        hmac_secret="example-hmac-secret-not-for-production",
        policy=SpendPolicy(max_per_action_cents=50_000, max_per_run_cents=20_000),
        agent_id="mcp-payments",
        run_id="mcp-run-1",
    )
    tool = guarded_mcp_tool(guard, refund_handler, action_type="refund", tool_name="refund_charge")
    arguments = {
        "target_id": "ch_demo_003",
        "amount_cents": 6_000,
        "intent_key": "ticket-1044",
        "currency": "USD",
    }
    first = tool(arguments)
    retry = tool(arguments)
    print("first MCP result:", first)
    print("retry MCP result:", retry)
    print("verify_ledger():", guard.verify_ledger().status)
    guard.close()


if __name__ == "__main__":
    main()
