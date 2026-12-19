"""LangGraph node helper. Works with plain callables; LangGraph is optional."""

from __future__ import annotations

from typing import Any, Callable, Mapping

from agent_pay_guard.client import PayGuard

State = dict[str, Any]
NodeFn = Callable[[State], Mapping[str, Any] | None]


def guarded_payment_node(
    guard: PayGuard,
    node: NodeFn,
    *,
    action_type: str,
    target_key: str = "target_id",
    amount_key: str = "amount_cents",
    intent_key: str = "intent_key",
    currency_key: str = "currency",
    tool_name: str | None = None,
) -> NodeFn:
    """Return a LangGraph-compatible node that runs *node* through *guard*.

    The node reads payment fields from graph state and writes ``payment_result``
    (or ``payment_error``) back into the returned state update.
    """

    def wrapped(state: State) -> dict[str, Any]:
        target_id = str(state[target_key])
        amount_cents = int(state[amount_key])
        intent = str(state.get(intent_key) or f"{action_type}:{target_id}:{amount_cents}")
        currency = str(state.get(currency_key) or guard.policy.currency)

        def invoke(idempotency_key: str | None = None) -> Any:
            payload = dict(state)
            if idempotency_key is not None:
                payload["idempotency_key"] = idempotency_key
            return node(payload)

        try:
            result = guard.execute(
                action_type=action_type,
                target_id=target_id,
                amount_cents=amount_cents,
                currency=currency,
                intent_key=intent,
                tool_name=tool_name or getattr(node, "__name__", "langgraph_payment_node"),
                inputs={
                    "target_id": target_id,
                    "amount_cents": amount_cents,
                    "intent_key": intent,
                    "currency": currency,
                },
                fn=invoke,
            )
        except Exception as exc:  # noqa: BLE001 - surface guard/payment errors into graph state
            return {"payment_error": {"type": type(exc).__name__, "message": str(exc)}}
        update: dict[str, Any] = {"payment_result": result, "payment_error": None}
        if isinstance(result, Mapping):
            update.update({k: v for k, v in result.items() if k not in update})
        return update

    wrapped.__name__ = getattr(node, "__name__", "guarded_payment_node")
    wrapped.__doc__ = node.__doc__
    return wrapped
