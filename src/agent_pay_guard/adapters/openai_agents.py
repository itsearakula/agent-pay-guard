"""OpenAI Agents SDK helper. The SDK itself is an optional dependency."""

from __future__ import annotations

from typing import Any, Callable

from agent_pay_guard.client import PayGuard
from agent_pay_guard.decorator import pay_guard


def guarded_function_tool(
    guard: PayGuard,
    fn: Callable[..., Any],
    *,
    action_type: str,
    target_arg: str,
    amount_arg: str,
    intent_arg: str | None = None,
    currency_arg: str | None = None,
    tool_name: str | None = None,
) -> Callable[..., Any]:
    """Wrap *fn* with PayGuard, then with ``function_tool`` when the Agents SDK is installed.

    If ``agents`` is not importable, the guarded callable is returned so the same
    function can still be unit-tested without the SDK.
    """
    wrapped = pay_guard(
        action_type=action_type,
        target_arg=target_arg,
        amount_arg=amount_arg,
        intent_arg=intent_arg,
        currency_arg=currency_arg,
        tool_name=tool_name or fn.__name__,
        guard=guard,
    )(fn)
    try:
        from agents import function_tool  # type: ignore[import-not-found]
    except ImportError:
        return wrapped
    return function_tool(wrapped)
