"""Typed records stored by the ledger and returned by policy checks."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal


ActionStatus = Literal[
    "IN_FLIGHT",
    "IN_DOUBT",
    "COMPLETED",
    "FAILED",
    "PENDING_APPROVAL",
    "APPROVED",
    "REJECTED",
    "BLOCKED",
]

PolicyDecision = Literal[
    "ALLOW",
    "DEDUPLICATED",
    "HELD",
    "BLOCKED",
    "APPROVED",
    "REJECTED",
    "IN_DOUBT",
    "FAILED",
]

RESERVED_STATUSES: frozenset[str] = frozenset(
    {"IN_FLIGHT", "IN_DOUBT", "COMPLETED", "PENDING_APPROVAL", "APPROVED"}
)


@dataclass(frozen=True)
class SpendPolicy:
    """Hard caps and the dual-control threshold, all in integer minor units (cents)."""

    max_per_action_cents: int | None = None
    max_per_run_cents: int | None = None
    max_daily_cents: int | None = None
    approval_threshold_cents: int | None = None
    currency: str = "USD"

    def __post_init__(self) -> None:
        for name in (
            "max_per_action_cents",
            "max_per_run_cents",
            "max_daily_cents",
            "approval_threshold_cents",
        ):
            value = getattr(self, name)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer number of cents")
        currency = self.currency.upper()
        if len(currency) != 3 or not currency.isalpha():
            raise ValueError("currency must be a 3-letter ISO 4217 code")
        object.__setattr__(self, "currency", currency)


@dataclass
class ActionRecord:
    """One row in the idempotency ledger."""

    idempotency_key: str
    action_type: str
    target_id: str
    amount_cents: int
    currency: str
    intent_key: str
    status: ActionStatus
    run_id: str
    agent_id: str
    tool_name: str
    inputs_hash: str
    created_at: str
    updated_at: str
    day: str
    result_json: str | None = None
    error: str | None = None
    approval_token: str | None = None
    approver: str | None = None
    reject_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ActionRecord":
        return cls(**{k: data[k] for k in cls.__dataclass_fields__})


@dataclass
class Receipt:
    """Tamper-evident, hash-chained record of a policy decision."""

    receipt_id: str
    timestamp: str
    agent_id: str
    run_id: str
    tool_name: str
    action_type: str
    target_id: str
    amount_cents: int
    currency: str
    inputs_hash: str
    policy_decision: PolicyDecision
    idempotency_key: str
    previous_receipt_hash: str
    intent_key: str = ""
    detail: str = ""
    receipt_hash: str = ""
    hmac: str = ""

    def body(self) -> dict[str, Any]:
        payload = asdict(self)
        payload.pop("receipt_hash", None)
        payload.pop("hmac", None)
        return payload

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Receipt":
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        return cls(**known)


@dataclass
class LedgerVerification:
    """Result of walking the signed receipt chain."""

    status: Literal["VALID", "TAMPERED", "EMPTY"]
    receipt_count: int
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in {"VALID", "EMPTY"}

    def __bool__(self) -> bool:
        return self.ok

    def __str__(self) -> str:
        return self.status
