"""PayGuard client: the single choke point for money-moving tool calls."""

from __future__ import annotations

import inspect
import json
import os
import secrets
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Literal, Mapping

from agent_pay_guard.exceptions import (
    ActionInFlight,
    ApprovalRejected,
    ApprovalRequired,
    DuplicateActionBlocked,
    PayGuardConfigError,
    SpendCapExceeded,
)
from agent_pay_guard.hashing import hash_inputs, idempotency_key as make_idempotency_key
from agent_pay_guard.models import ActionRecord, LedgerVerification, Receipt, SpendPolicy
from agent_pay_guard.policy import enforce_action_cap, enforce_caps, requires_approval
from agent_pay_guard.receipts import append_signed_receipt, utc_now_iso, utc_today, verify_store
from agent_pay_guard.store import LedgerStore, SQLiteStore, wait_for_terminal

DuplicatePolicy = Literal["return_cached", "raise"]
Fn = Callable[..., Any]

_TIMEOUT_TYPES: tuple[type[BaseException], ...] = (TimeoutError,)
try:
    import socket

    _TIMEOUT_TYPES = (TimeoutError, socket.timeout)
except ImportError:  # pragma: no cover
    pass


def _is_timeout(exc: BaseException) -> bool:
    if isinstance(exc, _TIMEOUT_TYPES):
        return True
    name = type(exc).__name__.lower()
    return "timeout" in name


def _validate_amount(amount_cents: int) -> int:
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
        raise TypeError("amount_cents must be an integer number of minor units (cents)")
    if amount_cents < 0:
        raise ValueError("amount_cents must be >= 0")
    return amount_cents


def _validate_currency(currency: str) -> str:
    code = currency.upper()
    if len(code) != 3 or not code.isalpha():
        raise ValueError("currency must be a 3-letter ISO 4217 code")
    return code


def _serialize_result(result: Any) -> str:
    try:
        return json.dumps(result, sort_keys=True, default=str)
    except TypeError:
        return json.dumps({"_repr": repr(result)})


def _deserialize_result(payload: str | None) -> Any:
    if payload is None:
        return None
    return json.loads(payload)


def _sidecar_path(db_path: Path) -> Path:
    return db_path.with_suffix(db_path.suffix + ".hmac")


def _write_sidecar(db_path: Path, secret: str) -> None:
    sidecar = _sidecar_path(db_path)
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    sidecar.write_text(secret + "\n", encoding="utf-8")
    try:
        os.chmod(sidecar, 0o600)
    except OSError:
        pass


def _load_or_create_secret(
    *,
    explicit: str | None,
    db_path: Path | None,
    store: LedgerStore,
) -> str:
    if explicit:
        if db_path is not None:
            _write_sidecar(db_path, explicit)
        return explicit
    env = os.environ.get("AGENT_PAY_GUARD_HMAC_SECRET")
    if env:
        if db_path is not None and not _sidecar_path(db_path).exists():
            _write_sidecar(db_path, env)
        return env
    if db_path is not None:
        sidecar = _sidecar_path(db_path)
        if sidecar.exists():
            return sidecar.read_text(encoding="utf-8").strip()
        if store.list_receipts():
            raise PayGuardConfigError(
                "ledger has receipts but no HMAC secret was provided; set "
                "AGENT_PAY_GUARD_HMAC_SECRET or keep the .hmac sidecar file"
            )
        secret = secrets.token_hex(32)
        _write_sidecar(db_path, secret)
        store.set_meta("hmac_sidecar", str(sidecar))
        return secret
    existing = store.get_meta("hmac_secret_ephemeral")
    if existing:
        return existing
    secret = secrets.token_hex(32)
    store.set_meta("hmac_secret_ephemeral", secret)
    return secret


class PayGuard:
    """Wrap money-moving callables with idempotency, caps, approvals, and receipts.

    Parameters
    ----------
    db_path:
        SQLite ledger path. Ignored when *store* is provided. Defaults to
        ``.agent-pay-guard/ledger.sqlite``.
    store:
        Optional custom :class:`~agent_pay_guard.store.LedgerStore`.
    policy:
        Spend caps and approval threshold.
    hmac_secret:
        HMAC key for receipt signatures. Falls back to ``AGENT_PAY_GUARD_HMAC_SECRET``,
        then to a sidecar file next to the SQLite database.
    duplicate_policy:
        ``return_cached`` (default) replays the original result on retry.
        ``raise`` raises :class:`DuplicateActionBlocked`.
    """

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        store: LedgerStore | None = None,
        policy: SpendPolicy | None = None,
        hmac_secret: str | None = None,
        agent_id: str = "agent",
        run_id: str | None = None,
        duplicate_policy: DuplicatePolicy = "return_cached",
        inflight_wait_s: float = 5.0,
    ) -> None:
        if duplicate_policy not in {"return_cached", "raise"}:
            raise PayGuardConfigError("duplicate_policy must be 'return_cached' or 'raise'")
        self.policy = policy or SpendPolicy()
        self.agent_id = agent_id
        self.run_id = run_id or f"run_{uuid.uuid4().hex[:12]}"
        self.duplicate_policy = duplicate_policy
        self.inflight_wait_s = inflight_wait_s
        self._lock = threading.RLock()
        self._owns_store = store is None
        if store is not None:
            self.store = store
            self.db_path = Path(db_path) if db_path is not None else None
        else:
            if db_path is not None and str(db_path) == ":memory:":
                self.db_path = None
                self.store = SQLiteStore(":memory:")
            else:
                self.db_path = (
                    Path(db_path) if db_path is not None else Path(".agent-pay-guard") / "ledger.sqlite"
                )
                self.store = SQLiteStore(self.db_path)
        self.hmac_secret = _load_or_create_secret(
            explicit=hmac_secret,
            db_path=self.db_path,
            store=self.store,
        )

    def close(self) -> None:
        if self._owns_store:
            self.store.close()

    def __enter__(self) -> "PayGuard":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def new_run(self, run_id: str | None = None) -> str:
        self.run_id = run_id or f"run_{uuid.uuid4().hex[:12]}"
        return self.run_id

    def idempotency_key(
        self,
        *,
        action_type: str,
        target_id: str,
        amount_cents: int,
        currency: str | None = None,
        intent_key: str,
    ) -> str:
        return make_idempotency_key(
            action_type=action_type,
            target_id=target_id,
            amount_cents=_validate_amount(amount_cents),
            currency=_validate_currency(currency or self.policy.currency),
            intent_key=intent_key,
        )

    def execute(
        self,
        *,
        action_type: str,
        target_id: str,
        amount_cents: int,
        intent_key: str,
        fn: Fn,
        currency: str | None = None,
        tool_name: str | None = None,
        inputs: Mapping[str, Any] | None = None,
        run_id: str | None = None,
        agent_id: str | None = None,
    ) -> Any:
        """Run *fn* under the guard. Never calls *fn* until policy checks pass."""
        amount_cents = _validate_amount(amount_cents)
        currency = _validate_currency(currency or self.policy.currency)
        if not action_type or not target_id or not intent_key:
            raise ValueError("action_type, target_id, and intent_key are required")
        tool = tool_name or getattr(fn, "__name__", "tool")
        run = run_id or self.run_id
        agent = agent_id or self.agent_id
        inputs_digest = hash_inputs(inputs)
        key = make_idempotency_key(
            action_type=action_type,
            target_id=target_id,
            amount_cents=amount_cents,
            currency=currency,
            intent_key=intent_key,
        )
        day = utc_today()

        with self._lock:
            existing = self.store.get_action(key)
            if existing is not None:
                replay = self._handle_existing(
                    existing,
                    tool_name=tool,
                    inputs_hash=inputs_digest,
                    run_id=run,
                    agent_id=agent,
                )
                if replay is not _RETRY:
                    return replay
                # IN_DOUBT / FAILED / APPROVED: fall through and (re)execute.
                record = existing
            else:
                record = None

            if record is None or record.status in {"FAILED"}:
                self._preflight_new_or_retry(
                    key=key,
                    action_type=action_type,
                    target_id=target_id,
                    amount_cents=amount_cents,
                    currency=currency,
                    intent_key=intent_key,
                    tool_name=tool,
                    inputs_hash=inputs_digest,
                    run_id=run,
                    agent_id=agent,
                    day=day,
                    existing=record,
                )
                record = self.store.get_action(key)
                assert record is not None
                if record.status == "PENDING_APPROVAL":
                    raise ApprovalRequired(
                        (
                            f"{action_type} of {amount_cents} {currency} to {target_id} "
                            f"held for approval (token {record.approval_token})"
                        ),
                        approval_token=record.approval_token or "",
                        idempotency_key=key,
                        amount_cents=amount_cents,
                        currency=currency,
                        action_type=action_type,
                        target_id=target_id,
                    )
            elif record.status in {"IN_DOUBT", "APPROVED"}:
                try:
                    enforce_caps(
                        policy=self.policy,
                        store=self.store,
                        amount_cents=amount_cents,
                        run_id=run,
                        day=day,
                        exclude_key=key,
                    )
                except SpendCapExceeded as exc:
                    self._mark_blocked(record, exc, tool, inputs_digest, run, agent)
                    raise
                record.status = "IN_FLIGHT"
                record.updated_at = utc_now_iso()
                record.run_id = run
                self.store.update_action(record)
            else:
                raise ActionInFlight(
                    f"action {key} is in unexpected status {record.status}",
                    idempotency_key=key,
                )

        return self._invoke(
            fn=fn,
            record=record,
            key=key,
            tool_name=tool,
            inputs_hash=inputs_digest,
            run_id=run,
            agent_id=agent,
        )

    def approve(self, approval_token: str, *, approver: str) -> ActionRecord:
        """Release a held action. The caller must re-invoke the tool to execute it."""
        if not approver:
            raise ValueError("approver is required for dual-control release")
        with self._lock:
            record = self.store.get_action_by_token(approval_token)
            if record is None:
                raise PayGuardConfigError(f"unknown approval token: {approval_token}")
            if record.status != "PENDING_APPROVAL":
                raise PayGuardConfigError(
                    f"token {approval_token} is not pending (status={record.status})"
                )
            record.status = "APPROVED"
            record.approver = approver
            record.updated_at = utc_now_iso()
            self.store.update_action(record)
            append_signed_receipt(
                self.store,
                self.hmac_secret,
                agent_id=self.agent_id,
                run_id=record.run_id,
                tool_name=record.tool_name,
                action_type=record.action_type,
                target_id=record.target_id,
                amount_cents=record.amount_cents,
                currency=record.currency,
                inputs_hash=record.inputs_hash,
                policy_decision="APPROVED",
                idempotency_key=record.idempotency_key,
                intent_key=record.intent_key,
                detail=f"approved by {approver}",
            )
            return record

    def reject(self, approval_token: str, *, approver: str, reason: str = "") -> ActionRecord:
        if not approver:
            raise ValueError("approver is required for dual-control rejection")
        with self._lock:
            record = self.store.get_action_by_token(approval_token)
            if record is None:
                raise PayGuardConfigError(f"unknown approval token: {approval_token}")
            if record.status != "PENDING_APPROVAL":
                raise PayGuardConfigError(
                    f"token {approval_token} is not pending (status={record.status})"
                )
            record.status = "REJECTED"
            record.approver = approver
            record.reject_reason = reason
            record.updated_at = utc_now_iso()
            self.store.update_action(record)
            append_signed_receipt(
                self.store,
                self.hmac_secret,
                agent_id=self.agent_id,
                run_id=record.run_id,
                tool_name=record.tool_name,
                action_type=record.action_type,
                target_id=record.target_id,
                amount_cents=record.amount_cents,
                currency=record.currency,
                inputs_hash=record.inputs_hash,
                policy_decision="REJECTED",
                idempotency_key=record.idempotency_key,
                intent_key=record.intent_key,
                detail=f"rejected by {approver}: {reason}".strip(),
            )
            return record

    def pending(self) -> list[ActionRecord]:
        return self.store.list_actions(status="PENDING_APPROVAL")

    def receipts(self) -> list[Receipt]:
        return self.store.list_receipts()

    def verify_ledger(self) -> LedgerVerification:
        return verify_store(self.store, self.hmac_secret)

    def protect(
        self,
        fn: Fn | None = None,
        *,
        action_type: str,
        target_arg: str,
        amount_arg: str,
        intent_arg: str | None = None,
        currency_arg: str | None = None,
        tool_name: str | None = None,
    ) -> Any:
        """Decorator that routes *fn* through :meth:`execute`."""
        from agent_pay_guard.decorator import pay_guard

        decorator = pay_guard(
            action_type=action_type,
            target_arg=target_arg,
            amount_arg=amount_arg,
            intent_arg=intent_arg,
            currency_arg=currency_arg,
            tool_name=tool_name,
            guard=self,
        )
        if fn is None:
            return decorator
        return decorator(fn)

    def _handle_existing(
        self,
        existing: ActionRecord,
        *,
        tool_name: str,
        inputs_hash: str,
        run_id: str,
        agent_id: str,
    ) -> Any:
        status = existing.status
        if status == "COMPLETED":
            cached = _deserialize_result(existing.result_json)
            append_signed_receipt(
                self.store,
                self.hmac_secret,
                agent_id=agent_id,
                run_id=run_id,
                tool_name=tool_name,
                action_type=existing.action_type,
                target_id=existing.target_id,
                amount_cents=existing.amount_cents,
                currency=existing.currency,
                inputs_hash=inputs_hash,
                policy_decision="DEDUPLICATED",
                idempotency_key=existing.idempotency_key,
                intent_key=existing.intent_key,
                detail="replayed cached result",
            )
            if self.duplicate_policy == "raise":
                raise DuplicateActionBlocked(
                    f"duplicate action blocked for key {existing.idempotency_key}",
                    idempotency_key=existing.idempotency_key,
                    cached_result=cached,
                )
            return cached
        if status == "PENDING_APPROVAL":
            append_signed_receipt(
                self.store,
                self.hmac_secret,
                agent_id=agent_id,
                run_id=run_id,
                tool_name=tool_name,
                action_type=existing.action_type,
                target_id=existing.target_id,
                amount_cents=existing.amount_cents,
                currency=existing.currency,
                inputs_hash=inputs_hash,
                policy_decision="HELD",
                idempotency_key=existing.idempotency_key,
                intent_key=existing.intent_key,
                detail=f"still pending approval token={existing.approval_token}",
            )
            raise ApprovalRequired(
                (
                    f"{existing.action_type} of {existing.amount_cents} {existing.currency} "
                    f"held for approval (token {existing.approval_token})"
                ),
                approval_token=existing.approval_token or "",
                idempotency_key=existing.idempotency_key,
                amount_cents=existing.amount_cents,
                currency=existing.currency,
                action_type=existing.action_type,
                target_id=existing.target_id,
            )
        if status == "REJECTED":
            append_signed_receipt(
                self.store,
                self.hmac_secret,
                agent_id=agent_id,
                run_id=run_id,
                tool_name=tool_name,
                action_type=existing.action_type,
                target_id=existing.target_id,
                amount_cents=existing.amount_cents,
                currency=existing.currency,
                inputs_hash=inputs_hash,
                policy_decision="REJECTED",
                idempotency_key=existing.idempotency_key,
                intent_key=existing.intent_key,
                detail=existing.reject_reason or "rejected",
            )
            raise ApprovalRejected(
                f"action {existing.idempotency_key} was rejected",
                approval_token=existing.approval_token or "",
                reason=existing.reject_reason,
            )
        if status == "BLOCKED":
            append_signed_receipt(
                self.store,
                self.hmac_secret,
                agent_id=agent_id,
                run_id=run_id,
                tool_name=tool_name,
                action_type=existing.action_type,
                target_id=existing.target_id,
                amount_cents=existing.amount_cents,
                currency=existing.currency,
                inputs_hash=inputs_hash,
                policy_decision="BLOCKED",
                idempotency_key=existing.idempotency_key,
                intent_key=existing.intent_key,
                detail=existing.error or "previously blocked",
            )
            raise SpendCapExceeded(
                existing.error or "action previously blocked by spend cap",
                cap_name="previous_block",
                limit_cents=0,
                attempted_cents=existing.amount_cents,
                consumed_cents=0,
            )
        if status == "IN_FLIGHT":
            waited = wait_for_terminal(
                self.store,
                existing.idempotency_key,
                timeout_s=self.inflight_wait_s,
            )
            if waited is None:
                raise ActionInFlight(
                    f"action {existing.idempotency_key} disappeared while waiting",
                    idempotency_key=existing.idempotency_key,
                )
            if waited.status == "IN_FLIGHT":
                raise ActionInFlight(
                    f"action {existing.idempotency_key} is still in flight",
                    idempotency_key=existing.idempotency_key,
                )
            return self._handle_existing(
                waited,
                tool_name=tool_name,
                inputs_hash=inputs_hash,
                run_id=run_id,
                agent_id=agent_id,
            )
        if status in {"IN_DOUBT", "FAILED", "APPROVED"}:
            return _RETRY
        raise ActionInFlight(
            f"action {existing.idempotency_key} has unsupported status {status}",
            idempotency_key=existing.idempotency_key,
        )

    def _preflight_new_or_retry(
        self,
        *,
        key: str,
        action_type: str,
        target_id: str,
        amount_cents: int,
        currency: str,
        intent_key: str,
        tool_name: str,
        inputs_hash: str,
        run_id: str,
        agent_id: str,
        day: str,
        existing: ActionRecord | None,
    ) -> None:
        now = utc_now_iso()

        def block(exc: SpendCapExceeded) -> None:
            blocked = existing or ActionRecord(
                idempotency_key=key,
                action_type=action_type,
                target_id=target_id,
                amount_cents=amount_cents,
                currency=currency,
                intent_key=intent_key,
                status="BLOCKED",
                run_id=run_id,
                agent_id=agent_id,
                tool_name=tool_name,
                inputs_hash=inputs_hash,
                created_at=now,
                updated_at=now,
                day=day,
                error=str(exc),
            )
            if existing is None:
                claimed = self.store.claim_action(blocked)
                if claimed is not None:
                    raise ActionInFlight(
                        f"concurrent claim for {key}",
                        idempotency_key=key,
                    ) from exc
            else:
                blocked.status = "BLOCKED"
                blocked.error = str(exc)
                blocked.updated_at = now
                self.store.update_action(blocked)
            append_signed_receipt(
                self.store,
                self.hmac_secret,
                agent_id=agent_id,
                run_id=run_id,
                tool_name=tool_name,
                action_type=action_type,
                target_id=target_id,
                amount_cents=amount_cents,
                currency=currency,
                inputs_hash=inputs_hash,
                policy_decision="BLOCKED",
                idempotency_key=key,
                intent_key=intent_key,
                detail=str(exc),
            )
            raise exc

        try:
            enforce_action_cap(policy=self.policy, amount_cents=amount_cents)
        except SpendCapExceeded as exc:
            block(exc)

        if requires_approval(self.policy, amount_cents) and (
            existing is None or existing.status != "APPROVED"
        ):
            token = f"appr_{secrets.token_urlsafe(16)}"
            held = existing or ActionRecord(
                idempotency_key=key,
                action_type=action_type,
                target_id=target_id,
                amount_cents=amount_cents,
                currency=currency,
                intent_key=intent_key,
                status="PENDING_APPROVAL",
                run_id=run_id,
                agent_id=agent_id,
                tool_name=tool_name,
                inputs_hash=inputs_hash,
                created_at=now,
                updated_at=now,
                day=day,
                approval_token=token,
            )
            held.status = "PENDING_APPROVAL"
            held.approval_token = held.approval_token or token
            held.updated_at = now
            if existing is None:
                claimed = self.store.claim_action(held)
                if claimed is not None:
                    raise ActionInFlight(
                        f"concurrent claim for {key}",
                        idempotency_key=key,
                    )
            else:
                self.store.update_action(held)
            append_signed_receipt(
                self.store,
                self.hmac_secret,
                agent_id=agent_id,
                run_id=run_id,
                tool_name=tool_name,
                action_type=action_type,
                target_id=target_id,
                amount_cents=amount_cents,
                currency=currency,
                inputs_hash=inputs_hash,
                policy_decision="HELD",
                idempotency_key=key,
                intent_key=intent_key,
                detail=f"approval token {held.approval_token}",
            )
            return

        try:
            enforce_caps(
                policy=self.policy,
                store=self.store,
                amount_cents=amount_cents,
                run_id=run_id,
                day=day,
                exclude_key=key if existing is not None else None,
            )
        except SpendCapExceeded as exc:
            block(exc)

        inflight = existing or ActionRecord(
            idempotency_key=key,
            action_type=action_type,
            target_id=target_id,
            amount_cents=amount_cents,
            currency=currency,
            intent_key=intent_key,
            status="IN_FLIGHT",
            run_id=run_id,
            agent_id=agent_id,
            tool_name=tool_name,
            inputs_hash=inputs_hash,
            created_at=now,
            updated_at=now,
            day=day,
        )
        inflight.status = "IN_FLIGHT"
        inflight.updated_at = now
        inflight.error = None
        if existing is None:
            claimed = self.store.claim_action(inflight)
            if claimed is not None:
                raise ActionInFlight(
                    f"concurrent claim for {key}",
                    idempotency_key=key,
                )
        else:
            self.store.update_action(inflight)

    def _mark_blocked(
        self,
        record: ActionRecord,
        exc: SpendCapExceeded,
        tool_name: str,
        inputs_hash: str,
        run_id: str,
        agent_id: str,
    ) -> None:
        record.status = "BLOCKED"
        record.error = str(exc)
        record.updated_at = utc_now_iso()
        self.store.update_action(record)
        append_signed_receipt(
            self.store,
            self.hmac_secret,
            agent_id=agent_id,
            run_id=run_id,
            tool_name=tool_name,
            action_type=record.action_type,
            target_id=record.target_id,
            amount_cents=record.amount_cents,
            currency=record.currency,
            inputs_hash=inputs_hash,
            policy_decision="BLOCKED",
            idempotency_key=record.idempotency_key,
            intent_key=record.intent_key,
            detail=str(exc),
        )

    def _invoke(
        self,
        *,
        fn: Fn,
        record: ActionRecord,
        key: str,
        tool_name: str,
        inputs_hash: str,
        run_id: str,
        agent_id: str,
    ) -> Any:
        try:
            result = _call_with_optional_key(fn, key)
        except Exception as exc:
            timeout = _is_timeout(exc)
            record.status = "IN_DOUBT" if timeout else "FAILED"
            record.error = f"{type(exc).__name__}: {exc}"
            record.updated_at = utc_now_iso()
            self.store.update_action(record)
            append_signed_receipt(
                self.store,
                self.hmac_secret,
                agent_id=agent_id,
                run_id=run_id,
                tool_name=tool_name,
                action_type=record.action_type,
                target_id=record.target_id,
                amount_cents=record.amount_cents,
                currency=record.currency,
                inputs_hash=inputs_hash,
                policy_decision="IN_DOUBT" if timeout else "FAILED",
                idempotency_key=key,
                intent_key=record.intent_key,
                detail=record.error or "",
            )
            raise

        record.status = "COMPLETED"
        record.result_json = _serialize_result(result)
        record.error = None
        record.updated_at = utc_now_iso()
        self.store.update_action(record)
        append_signed_receipt(
            self.store,
            self.hmac_secret,
            agent_id=agent_id,
            run_id=run_id,
            tool_name=tool_name,
            action_type=record.action_type,
            target_id=record.target_id,
            amount_cents=record.amount_cents,
            currency=record.currency,
            inputs_hash=inputs_hash,
            policy_decision="ALLOW",
            idempotency_key=key,
            intent_key=record.intent_key,
            detail="executed",
        )
        return result


_RETRY = object()


def _call_with_optional_key(fn: Fn, key: str) -> Any:
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn()
    params = signature.parameters
    if "idempotency_key" in params:
        return fn(idempotency_key=key)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(idempotency_key=key)
    return fn()


_default_guard: PayGuard | None = None


def configure(**kwargs: Any) -> PayGuard:
    """Install a process-wide default :class:`PayGuard` used by :func:`pay_guard`."""
    global _default_guard
    if _default_guard is not None:
        _default_guard.close()
    _default_guard = PayGuard(**kwargs)
    return _default_guard


def get_default_guard() -> PayGuard:
    if _default_guard is None:
        raise PayGuardConfigError(
            "no default PayGuard configured; pass guard=... or call configure()"
        )
    return _default_guard


def verify_ledger(
    db_path: str | Path | None = None,
    *,
    store: LedgerStore | None = None,
    hmac_secret: str | None = None,
) -> LedgerVerification:
    """Verify the signed receipt chain for a ledger database or store."""
    owns = False
    if store is None:
        path = Path(db_path) if db_path is not None else Path(".agent-pay-guard") / "ledger.sqlite"
        store = SQLiteStore(path)
        owns = True
        secret = _load_or_create_secret(explicit=hmac_secret, db_path=path, store=store)
    else:
        path = Path(db_path) if db_path is not None else None
        secret = _load_or_create_secret(explicit=hmac_secret, db_path=path, store=store)
    try:
        return verify_store(store, secret)
    finally:
        if owns:
            store.close()
