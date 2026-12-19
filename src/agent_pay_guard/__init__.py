"""agent-pay-guard: stop AI agents from silently moving money twice."""

from agent_pay_guard.client import PayGuard, configure, get_default_guard, verify_ledger
from agent_pay_guard.decorator import pay_guard
from agent_pay_guard.exceptions import (
    ActionInFlight,
    ApprovalRejected,
    ApprovalRequired,
    DuplicateActionBlocked,
    LedgerIntegrityError,
    PayGuardConfigError,
    PayGuardError,
    SpendCapExceeded,
)
from agent_pay_guard.models import ActionRecord, LedgerVerification, Receipt, SpendPolicy
from agent_pay_guard.store import MemoryStore, SQLiteStore

__version__ = "0.1.0"

__all__ = [
    "ActionInFlight",
    "ActionRecord",
    "ApprovalRejected",
    "ApprovalRequired",
    "DuplicateActionBlocked",
    "LedgerIntegrityError",
    "LedgerVerification",
    "MemoryStore",
    "PayGuard",
    "PayGuardConfigError",
    "PayGuardError",
    "Receipt",
    "SQLiteStore",
    "SpendCapExceeded",
    "SpendPolicy",
    "configure",
    "get_default_guard",
    "pay_guard",
    "verify_ledger",
    "__version__",
]
