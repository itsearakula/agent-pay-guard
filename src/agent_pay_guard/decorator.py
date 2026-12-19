"""``@pay_guard`` decorator for money-moving tool functions."""

from __future__ import annotations

import functools
import inspect
from typing import Any, Callable, TypeVar

from agent_pay_guard.client import PayGuard, get_default_guard
from agent_pay_guard.hashing import canonical_dumps, sha256_hex

F = TypeVar("F", bound=Callable[..., Any])


def pay_guard(
    *,
    action_type: str,
    target_arg: str,
    amount_arg: str,
    intent_arg: str | None = None,
    currency_arg: str | None = None,
    tool_name: str | None = None,
    guard: PayGuard | None = None,
) -> Callable[[F], F]:
    """Wrap a money-moving function with idempotency, caps, approvals, and receipts.

    Example::

        @pay_guard(action_type="refund", target_arg="charge_id", amount_arg="amount_cents",
                   intent_arg="intent_key")
        def refund_charge(charge_id: str, amount_cents: int, intent_key: str) -> dict:
            ...
    """

    def decorator(fn: F) -> F:
        signature = inspect.signature(fn)
        accepts_key = "idempotency_key" in signature.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values()
        )

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            active = guard or get_default_guard()
            bound = signature.bind_partial(*args, **kwargs)
            bound.apply_defaults()
            arguments = dict(bound.arguments)
            target_id = str(arguments[target_arg])
            amount_cents = arguments[amount_arg]
            currency = str(arguments[currency_arg]) if currency_arg else None
            if intent_arg and arguments.get(intent_arg) is not None:
                intent_key = str(arguments[intent_arg])
            else:
                intent_key = sha256_hex(
                    canonical_dumps(
                        {
                            "tool": tool_name or fn.__name__,
                            "arguments": {
                                k: arguments[k] for k in arguments if k != "idempotency_key"
                            },
                        }
                    )
                )

            def invoke(idempotency_key: str | None = None) -> Any:
                if idempotency_key is not None and accepts_key:
                    call_kwargs = dict(kwargs)
                    call_kwargs["idempotency_key"] = idempotency_key
                    return fn(*args, **call_kwargs)
                return fn(*args, **kwargs)

            inputs = {key: value for key, value in arguments.items() if key != "idempotency_key"}
            return active.execute(
                action_type=action_type,
                target_id=target_id,
                amount_cents=amount_cents,
                currency=currency,
                intent_key=intent_key,
                tool_name=tool_name or fn.__name__,
                inputs=inputs,
                fn=invoke,
            )

        return wrapper  # type: ignore[return-value]

    return decorator
