from __future__ import annotations

from agent_pay_guard import PayGuard, pay_guard
from agent_pay_guard.adapters.langgraph import guarded_payment_node
from agent_pay_guard.adapters.mcp import guarded_mcp_tool
from agent_pay_guard.adapters.openai_agents import guarded_function_tool


def test_decorator_injects_idempotency_key(guard: PayGuard) -> None:
    seen: list[str | None] = []

    @pay_guard(
        action_type="refund",
        target_arg="charge_id",
        amount_arg="amount_cents",
        intent_arg="intent_key",
        guard=guard,
    )
    def refund_charge(
        charge_id: str,
        amount_cents: int,
        intent_key: str,
        idempotency_key: str | None = None,
    ) -> dict[str, str | None]:
        seen.append(idempotency_key)
        return {"charge_id": charge_id, "key": idempotency_key}

    first = refund_charge("ch_1", 1200, "ticket")
    second = refund_charge("ch_1", 1200, "ticket")
    assert first == second
    assert len(seen) == 1
    assert seen[0]


def test_langgraph_adapter_replays(guard: PayGuard) -> None:
    calls = {"n": 0}

    def node(state: dict) -> dict:
        calls["n"] += 1
        return {"status": "succeeded", "n": calls["n"]}

    wrapped = guarded_payment_node(guard, node, action_type="refund")
    state = {"target_id": "ch_lg", "amount_cents": 1500, "intent_key": "lg-1"}
    first = wrapped(state)
    second = wrapped(state)
    assert first["payment_result"]["n"] == 1
    assert second["payment_result"]["n"] == 1
    assert calls["n"] == 1


def test_mcp_adapter_replays(guard: PayGuard) -> None:
    calls = {"n": 0}

    def handler(arguments: dict) -> dict:
        calls["n"] += 1
        return {"ok": True, "key": arguments.get("idempotency_key")}

    tool = guarded_mcp_tool(guard, handler, action_type="refund")
    args = {"target_id": "ch_mcp", "amount_cents": 1800, "intent_key": "mcp-1"}
    first = tool(args)
    second = tool(args)
    assert first == second
    assert calls["n"] == 1
    assert first["key"]


def test_openai_adapter_without_sdk(guard: PayGuard) -> None:
    def refund_charge(charge_id: str, amount_cents: int, intent_key: str) -> dict[str, bool]:
        return {"ok": True}

    tool = guarded_function_tool(
        guard,
        refund_charge,
        action_type="refund",
        target_arg="charge_id",
        amount_arg="amount_cents",
        intent_arg="intent_key",
    )
    assert tool("ch_oa", 1100, "oa-1") == {"ok": True}
    assert tool("ch_oa", 1100, "oa-1") == {"ok": True}
