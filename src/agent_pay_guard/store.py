"""Pluggable ledger stores. SQLite is the default; MemoryStore is for tests."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Iterable, Protocol, runtime_checkable

from agent_pay_guard.models import RESERVED_STATUSES, ActionRecord, Receipt


@runtime_checkable
class LedgerStore(Protocol):
    """Persistence interface for actions, receipts, and metadata."""

    def claim_action(self, record: ActionRecord) -> ActionRecord | None:
        """Insert *record* if the idempotency key is new. Return the existing row otherwise."""

    def get_action(self, idempotency_key: str) -> ActionRecord | None: ...

    def get_action_by_token(self, approval_token: str) -> ActionRecord | None: ...

    def update_action(self, record: ActionRecord) -> None: ...

    def list_actions(
        self,
        *,
        run_id: str | None = None,
        day: str | None = None,
        status: str | None = None,
    ) -> list[ActionRecord]: ...

    def reserved_cents(
        self,
        *,
        run_id: str | None = None,
        day: str | None = None,
        exclude_key: str | None = None,
    ) -> int: ...

    def append_receipt(self, receipt: Receipt) -> None: ...

    def list_receipts(self) -> list[Receipt]: ...

    def last_receipt_hash(self) -> str: ...

    def get_meta(self, key: str) -> str | None: ...

    def set_meta(self, key: str, value: str) -> None: ...

    def close(self) -> None: ...


def _reserved_sum(records: Iterable[ActionRecord], exclude_key: str | None) -> int:
    total = 0
    for record in records:
        if exclude_key and record.idempotency_key == exclude_key:
            continue
        if record.status in RESERVED_STATUSES:
            total += record.amount_cents
    return total


class MemoryStore:
    """In-process store with the same atomic claim semantics as SQLite."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._actions: dict[str, ActionRecord] = {}
        self._tokens: dict[str, str] = {}
        self._receipts: list[Receipt] = []
        self._meta: dict[str, str] = {}

    def claim_action(self, record: ActionRecord) -> ActionRecord | None:
        with self._lock:
            existing = self._actions.get(record.idempotency_key)
            if existing is not None:
                return ActionRecord.from_dict(existing.to_dict())
            stored = ActionRecord.from_dict(record.to_dict())
            self._actions[record.idempotency_key] = stored
            if stored.approval_token:
                self._tokens[stored.approval_token] = stored.idempotency_key
            return None

    def get_action(self, idempotency_key: str) -> ActionRecord | None:
        with self._lock:
            existing = self._actions.get(idempotency_key)
            return ActionRecord.from_dict(existing.to_dict()) if existing else None

    def get_action_by_token(self, approval_token: str) -> ActionRecord | None:
        with self._lock:
            key = self._tokens.get(approval_token)
            if key is None:
                return None
            existing = self._actions.get(key)
            return ActionRecord.from_dict(existing.to_dict()) if existing else None

    def update_action(self, record: ActionRecord) -> None:
        with self._lock:
            previous = self._actions.get(record.idempotency_key)
            if previous and previous.approval_token and previous.approval_token != record.approval_token:
                self._tokens.pop(previous.approval_token, None)
            stored = ActionRecord.from_dict(record.to_dict())
            self._actions[record.idempotency_key] = stored
            if stored.approval_token:
                self._tokens[stored.approval_token] = stored.idempotency_key

    def list_actions(
        self,
        *,
        run_id: str | None = None,
        day: str | None = None,
        status: str | None = None,
    ) -> list[ActionRecord]:
        with self._lock:
            rows = [ActionRecord.from_dict(r.to_dict()) for r in self._actions.values()]
        if run_id is not None:
            rows = [r for r in rows if r.run_id == run_id]
        if day is not None:
            rows = [r for r in rows if r.day == day]
        if status is not None:
            rows = [r for r in rows if r.status == status]
        rows.sort(key=lambda r: r.created_at)
        return rows

    def reserved_cents(
        self,
        *,
        run_id: str | None = None,
        day: str | None = None,
        exclude_key: str | None = None,
    ) -> int:
        return _reserved_sum(self.list_actions(run_id=run_id, day=day), exclude_key)

    def append_receipt(self, receipt: Receipt) -> None:
        with self._lock:
            self._receipts.append(Receipt.from_dict(receipt.to_dict()))

    def list_receipts(self) -> list[Receipt]:
        with self._lock:
            return [Receipt.from_dict(r.to_dict()) for r in self._receipts]

    def last_receipt_hash(self) -> str:
        with self._lock:
            if not self._receipts:
                from agent_pay_guard.hashing import GENESIS_HASH

                return GENESIS_HASH
            return self._receipts[-1].receipt_hash

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            return self._meta.get(key)

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._meta[key] = value

    def close(self) -> None:
        return None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS actions (
    idempotency_key TEXT PRIMARY KEY,
    action_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,
    currency TEXT NOT NULL,
    intent_key TEXT NOT NULL,
    status TEXT NOT NULL,
    run_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    inputs_hash TEXT NOT NULL,
    result_json TEXT,
    error TEXT,
    approval_token TEXT UNIQUE,
    approver TEXT,
    reject_reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    day TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_actions_run ON actions(run_id);
CREATE INDEX IF NOT EXISTS idx_actions_day ON actions(day);
CREATE INDEX IF NOT EXISTS idx_actions_status ON actions(status);
CREATE TABLE IF NOT EXISTS receipts (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_id TEXT UNIQUE NOT NULL,
    payload_json TEXT NOT NULL,
    receipt_hash TEXT NOT NULL,
    previous_receipt_hash TEXT NOT NULL,
    hmac TEXT NOT NULL
);
"""


class SQLiteStore:
    """SQLite-backed ledger. Safe for threads and multiple processes via BEGIN IMMEDIATE."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path) if str(path) != ":memory:" else Path(":memory:")
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            ":memory:" if str(path) == ":memory:" else str(self.path),
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=30000")
        self._conn.executescript(_SCHEMA)

    def _begin(self) -> None:
        self._conn.execute("BEGIN IMMEDIATE")

    def _commit(self) -> None:
        self._conn.execute("COMMIT")

    def _rollback(self) -> None:
        try:
            self._conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass

    def claim_action(self, record: ActionRecord) -> ActionRecord | None:
        with self._lock:
            self._begin()
            try:
                row = self._conn.execute(
                    "SELECT * FROM actions WHERE idempotency_key = ?",
                    (record.idempotency_key,),
                ).fetchone()
                if row is not None:
                    self._commit()
                    return _row_to_action(row)
                self._insert_action(record)
                self._commit()
                return None
            except Exception:
                self._rollback()
                raise

    def get_action(self, idempotency_key: str) -> ActionRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM actions WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            return _row_to_action(row) if row else None

    def get_action_by_token(self, approval_token: str) -> ActionRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM actions WHERE approval_token = ?",
                (approval_token,),
            ).fetchone()
            return _row_to_action(row) if row else None

    def update_action(self, record: ActionRecord) -> None:
        with self._lock:
            self._begin()
            try:
                self._conn.execute(
                    """
                    UPDATE actions SET
                        status = ?,
                        result_json = ?,
                        error = ?,
                        approval_token = ?,
                        approver = ?,
                        reject_reason = ?,
                        updated_at = ?,
                        tool_name = ?,
                        inputs_hash = ?
                    WHERE idempotency_key = ?
                    """,
                    (
                        record.status,
                        record.result_json,
                        record.error,
                        record.approval_token,
                        record.approver,
                        record.reject_reason,
                        record.updated_at,
                        record.tool_name,
                        record.inputs_hash,
                        record.idempotency_key,
                    ),
                )
                self._commit()
            except Exception:
                self._rollback()
                raise

    def list_actions(
        self,
        *,
        run_id: str | None = None,
        day: str | None = None,
        status: str | None = None,
    ) -> list[ActionRecord]:
        clauses: list[str] = []
        params: list[str] = []
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if day is not None:
            clauses.append("day = ?")
            params.append(day)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM actions {where} ORDER BY created_at ASC",
                params,
            ).fetchall()
        return [_row_to_action(row) for row in rows]

    def reserved_cents(
        self,
        *,
        run_id: str | None = None,
        day: str | None = None,
        exclude_key: str | None = None,
    ) -> int:
        placeholders = ",".join("?" for _ in RESERVED_STATUSES)
        clauses = [f"status IN ({placeholders})"]
        params: list[object] = list(RESERVED_STATUSES)
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if day is not None:
            clauses.append("day = ?")
            params.append(day)
        if exclude_key is not None:
            clauses.append("idempotency_key != ?")
            params.append(exclude_key)
        sql = f"SELECT COALESCE(SUM(amount_cents), 0) AS total FROM actions WHERE {' AND '.join(clauses)}"
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        return int(row["total"] if row else 0)

    def append_receipt(self, receipt: Receipt) -> None:
        with self._lock:
            self._begin()
            try:
                self._conn.execute(
                    """
                    INSERT INTO receipts (receipt_id, payload_json, receipt_hash, previous_receipt_hash, hmac)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        receipt.receipt_id,
                        json.dumps(receipt.to_dict(), sort_keys=True),
                        receipt.receipt_hash,
                        receipt.previous_receipt_hash,
                        receipt.hmac,
                    ),
                )
                self._commit()
            except Exception:
                self._rollback()
                raise

    def list_receipts(self) -> list[Receipt]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM receipts ORDER BY seq ASC"
            ).fetchall()
        return [Receipt.from_dict(json.loads(row["payload_json"])) for row in rows]

    def last_receipt_hash(self) -> str:
        from agent_pay_guard.hashing import GENESIS_HASH

        with self._lock:
            row = self._conn.execute(
                "SELECT receipt_hash FROM receipts ORDER BY seq DESC LIMIT 1"
            ).fetchone()
        return str(row["receipt_hash"]) if row else GENESIS_HASH

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def tamper_receipt_payload(self, seq: int, payload: dict) -> None:
        """Test helper: overwrite a stored receipt without recomputing hashes."""
        with self._lock:
            self._conn.execute(
                "UPDATE receipts SET payload_json = ? WHERE seq = ?",
                (json.dumps(payload, sort_keys=True), seq),
            )

    def _insert_action(self, record: ActionRecord) -> None:
        self._conn.execute(
            """
            INSERT INTO actions (
                idempotency_key, action_type, target_id, amount_cents, currency, intent_key,
                status, run_id, agent_id, tool_name, inputs_hash, result_json, error,
                approval_token, approver, reject_reason, created_at, updated_at, day
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.idempotency_key,
                record.action_type,
                record.target_id,
                record.amount_cents,
                record.currency,
                record.intent_key,
                record.status,
                record.run_id,
                record.agent_id,
                record.tool_name,
                record.inputs_hash,
                record.result_json,
                record.error,
                record.approval_token,
                record.approver,
                record.reject_reason,
                record.created_at,
                record.updated_at,
                record.day,
            ),
        )


def _row_to_action(row: sqlite3.Row) -> ActionRecord:
    return ActionRecord(
        idempotency_key=row["idempotency_key"],
        action_type=row["action_type"],
        target_id=row["target_id"],
        amount_cents=int(row["amount_cents"]),
        currency=row["currency"],
        intent_key=row["intent_key"],
        status=row["status"],
        run_id=row["run_id"],
        agent_id=row["agent_id"],
        tool_name=row["tool_name"],
        inputs_hash=row["inputs_hash"],
        result_json=row["result_json"],
        error=row["error"],
        approval_token=row["approval_token"],
        approver=row["approver"],
        reject_reason=row["reject_reason"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        day=row["day"],
    )


def wait_for_terminal(
    store: LedgerStore,
    idempotency_key: str,
    *,
    timeout_s: float,
    poll_s: float = 0.01,
) -> ActionRecord | None:
    """Poll until the action leaves IN_FLIGHT or *timeout_s* elapses."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        record = store.get_action(idempotency_key)
        if record is None:
            return None
        if record.status != "IN_FLIGHT":
            return record
        time.sleep(poll_s)
    return store.get_action(idempotency_key)


def open_store(path: str | Path | None = None, store: LedgerStore | None = None) -> LedgerStore:
    if store is not None:
        return store
    if path is None:
        path = Path(".agent-pay-guard") / "ledger.sqlite"
    return SQLiteStore(path)
