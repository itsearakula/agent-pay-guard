"""Exception types raised by agent-pay-guard."""

from __future__ import annotations

from typing import Any


class PayGuardError(Exception):
    """Base error for all guard failures."""


class DuplicateActionBlocked(PayGuardError):
    """Raised when a duplicate money-moving call is rejected instead of replayed."""

    def __init__(
        self,
        message: str,
        *,
        idempotency_key: str,
        cached_result: Any = None,
    ) -> None:
        super().__init__(message)
        self.idempotency_key = idempotency_key
        self.cached_result = cached_result


class SpendCapExceeded(PayGuardError):
    """Raised when an action would breach a configured spend or velocity cap."""

    def __init__(
        self,
        message: str,
        *,
        cap_name: str,
        limit_cents: int,
        attempted_cents: int,
        consumed_cents: int,
    ) -> None:
        super().__init__(message)
        self.cap_name = cap_name
        self.limit_cents = limit_cents
        self.attempted_cents = attempted_cents
        self.consumed_cents = consumed_cents


class ApprovalRequired(PayGuardError):
    """Raised when an action is held for dual-control approval."""

    def __init__(
        self,
        message: str,
        *,
        approval_token: str,
        idempotency_key: str,
        amount_cents: int,
        currency: str,
        action_type: str,
        target_id: str,
    ) -> None:
        super().__init__(message)
        self.approval_token = approval_token
        self.idempotency_key = idempotency_key
        self.amount_cents = amount_cents
        self.currency = currency
        self.action_type = action_type
        self.target_id = target_id


class ApprovalRejected(PayGuardError):
    """Raised when a previously held action was rejected by an approver."""

    def __init__(self, message: str, *, approval_token: str, reason: str | None = None) -> None:
        super().__init__(message)
        self.approval_token = approval_token
        self.reason = reason


class ActionInFlight(PayGuardError):
    """Raised when a concurrent execution of the same idempotency key is still running."""

    def __init__(self, message: str, *, idempotency_key: str) -> None:
        super().__init__(message)
        self.idempotency_key = idempotency_key


class LedgerIntegrityError(PayGuardError):
    """Raised when the signed receipt chain fails verification."""


class PayGuardConfigError(PayGuardError):
    """Raised when the guard is misconfigured."""
