"""MCP tool-handler helper. The MCP SDK is optional."""

from __future__ import annotations

from typing import Any, Callable, Mapping

from agent_pay_guard.client import PayGuard


def guarded_mcp_tool(
    guard: PayGuard,
    handler: Callable[[Mapping[str, Any]], Any],
    *,
    action_type: str,
    target_field: str = "target_id",
    amount_field: str = "amount_cents",
    intent_field: str = "intent_key",
    currency_field: str = "currency",
    tool_name: str = "mcp_payment_tool",
) -> Callable[[Mapping[str, Any]], Any]:
    """Wrap an MCP tool handler so every invocation is ledgered and capped.

    The returned callable accepts the MCP ``arguments`` mapping and forwards a
    stable ``idempotency_key`` into the handler when the handler accepts it.
    """

    def wrapped(arguments: Mapping[str, Any]) -> Any:
        target_id = str(arguments[target_field])
        amount_cents = int(arguments[amount_field])
        intent = str(arguments.get(intent_field) or f"{action_type}:{target_id}:{amount_cents}")
        currency = str(arguments.get(currency_field) or guard.policy.currency)

        def invoke(idempotency_key: str | None = None) -> Any:
            payload = dict(arguments)
            if idempotency_key is not None:
                payload["idempotency_key"] = idempotency_key
            return handler(payload)

        return guard.execute(
            action_type=action_type,
            target_id=target_id,
            amount_cents=amount_cents,
            currency=currency,
            intent_key=intent,
            tool_name=tool_name,
            inputs=dict(arguments),
            fn=invoke,
        )

    wrapped.__name__ = tool_name
    return wrapped
