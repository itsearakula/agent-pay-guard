"""Fake payments backend that records the side effects that actually executed."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class PaymentTimeout(TimeoutError):
    """The request timed out. The payment may or may not have been applied."""


class PaymentNetworkError(ConnectionError):
    """The connection dropped. The payment may or may not have been applied."""


@dataclass
class SideEffect:
    seq: int
    kind: str
    target_id: str
    amount_cents: int
    intent_key: str
    idempotency_key: str | None


@dataclass
class FakePaymentsBackend:
    """In-memory stand-in for Stripe/ACH.

    ``faults`` maps ``(kind, target_id)`` to a list of faults applied to the
    first calls for that target, in order:

    - ``timeout_after``: apply the payment, then raise PaymentTimeout.
    - ``network_after``: apply the payment, then raise PaymentNetworkError.
    - ``network_before``: raise PaymentNetworkError without applying.

    If an ``idempotency_key`` is supplied and was already applied, the original
    result is replayed and no new side effect is recorded (like Stripe).
    """

    faults: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    effects: list[SideEffect] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    _by_key: dict[str, dict[str, Any]] = field(default_factory=dict)
    _fault_cursor: dict[tuple[str, str], int] = field(default_factory=dict)

    def pay(
        self,
        kind: str,
        target_id: str,
        amount_cents: int,
        intent_key: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "kind": kind,
                "target_id": target_id,
                "amount_cents": amount_cents,
                "intent_key": intent_key,
                "idempotency_key": idempotency_key,
            }
        )
        if idempotency_key and idempotency_key in self._by_key:
            replay = dict(self._by_key[idempotency_key])
            replay["replayed"] = True
            return replay

        fault_key = (kind, target_id)
        plan = self.faults.get(fault_key, [])
        idx = self._fault_cursor.get(fault_key, 0)
        fault = plan[idx] if idx < len(plan) else None
        if fault is not None:
            self._fault_cursor[fault_key] = idx + 1

        if fault == "network_before":
            raise PaymentNetworkError(
                f"connection reset before {kind} for {target_id} was sent"
            )

        effect = SideEffect(
            seq=len(self.effects) + 1,
            kind=kind,
            target_id=target_id,
            amount_cents=int(amount_cents),
            intent_key=intent_key,
            idempotency_key=idempotency_key,
        )
        self.effects.append(effect)
        result = {
            "id": f"{kind[:2]}_{effect.seq:04d}",
            "kind": kind,
            "target_id": target_id,
            "amount_cents": int(amount_cents),
            "status": "succeeded",
            "replayed": False,
        }
        if idempotency_key:
            self._by_key[idempotency_key] = result

        if fault == "timeout_after":
            raise PaymentTimeout(
                f"timeout waiting for processor response on {kind} {result['id']} ({target_id})"
            )
        if fault == "network_after":
            raise PaymentNetworkError(
                f"connection reset while reading processor response for {kind} "
                f"{result['id']} ({target_id})"
            )
        return result

    @property
    def moved_cents(self) -> int:
        return sum(e.amount_cents for e in self.effects)
