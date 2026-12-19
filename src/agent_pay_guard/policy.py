"""Pre-execution spend and velocity cap checks."""

from __future__ import annotations

from agent_pay_guard.exceptions import SpendCapExceeded
from agent_pay_guard.models import SpendPolicy
from agent_pay_guard.store import LedgerStore


def enforce_action_cap(*, policy: SpendPolicy, amount_cents: int) -> None:
    """Reject a single action that exceeds the per-action ceiling."""
    if policy.max_per_action_cents is not None and amount_cents > policy.max_per_action_cents:
        raise SpendCapExceeded(
            (
                f"action amount {amount_cents} cents exceeds max_per_action_cents "
                f"{policy.max_per_action_cents}"
            ),
            cap_name="max_per_action_cents",
            limit_cents=policy.max_per_action_cents,
            attempted_cents=amount_cents,
            consumed_cents=0,
        )


def enforce_caps(
    *,
    policy: SpendPolicy,
    store: LedgerStore,
    amount_cents: int,
    run_id: str,
    day: str,
    exclude_key: str | None = None,
) -> None:
    """Raise SpendCapExceeded if *amount_cents* would breach any configured cap.

    Caps are evaluated before the underlying payment API is invoked. Amounts already
    reserved by in-flight, held, approved, or completed actions count toward the totals.
    """
    enforce_action_cap(policy=policy, amount_cents=amount_cents)

    if policy.max_per_run_cents is not None:
        consumed = store.reserved_cents(run_id=run_id, exclude_key=exclude_key)
        if consumed + amount_cents > policy.max_per_run_cents:
            raise SpendCapExceeded(
                (
                    f"run spend {consumed + amount_cents} cents would exceed "
                    f"max_per_run_cents {policy.max_per_run_cents}"
                ),
                cap_name="max_per_run_cents",
                limit_cents=policy.max_per_run_cents,
                attempted_cents=amount_cents,
                consumed_cents=consumed,
            )

    if policy.max_daily_cents is not None:
        consumed = store.reserved_cents(day=day, exclude_key=exclude_key)
        if consumed + amount_cents > policy.max_daily_cents:
            raise SpendCapExceeded(
                (
                    f"daily spend {consumed + amount_cents} cents would exceed "
                    f"max_daily_cents {policy.max_daily_cents}"
                ),
                cap_name="max_daily_cents",
                limit_cents=policy.max_daily_cents,
                attempted_cents=amount_cents,
                consumed_cents=consumed,
            )


def requires_approval(policy: SpendPolicy, amount_cents: int) -> bool:
    threshold = policy.approval_threshold_cents
    return threshold is not None and amount_cents > threshold
