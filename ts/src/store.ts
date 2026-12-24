/** Pluggable ledger stores. SQLite is the default; MemoryStore is for tests. */

import { mkdirSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { GENESIS_HASH } from "./hashing.js";
import { RESERVED_STATUSES, cloneAction, type ActionRecord, type Receipt } from "./models.js";

/** Persistence interface for actions, receipts, and metadata. All methods are synchronous. */
export interface LedgerStore {
  /** Insert *record* if the idempotency key is new. Return the existing row otherwise. */
  claimAction(record: ActionRecord): ActionRecord | null;
  getAction(idempotencyKey: string): ActionRecord | null;
  getActionByToken(approvalToken: string): ActionRecord | null;
  updateAction(record: ActionRecord): void;
  listActions(filter?: { runId?: string; day?: string; status?: string }): ActionRecord[];
  reservedCents(filter?: { runId?: string; day?: string; excludeKey?: string }): number;
  appendReceipt(receipt: Receipt): void;
  listReceipts(): Receipt[];
  lastReceiptHash(): string;
  getMeta(key: string): string | null;
  setMeta(key: string, value: string): void;
  close(): void;
}

export interface ActionFilter {
  runId?: string;
  day?: string;
  status?: string;
}

function cloneReceipt(r: Receipt): Receipt {
  return { ...r };
}

/** In-process store with the same atomic claim semantics as SQLite. */
export class MemoryStore implements LedgerStore {
  private actions = new Map<string, ActionRecord>();
  private tokens = new Map<string, string>();
  private receipts: Receipt[] = [];
  private meta = new Map<string, string>();

  claimAction(record: ActionRecord): ActionRecord | null {
    const existing = this.actions.get(record.idempotency_key);
    if (existing) return cloneAction(existing);
    const stored = cloneAction(record);
    this.actions.set(stored.idempotency_key, stored);
    if (stored.approval_token) this.tokens.set(stored.approval_token, stored.idempotency_key);
    return null;
  }

  getAction(key: string): ActionRecord | null {
    const e = this.actions.get(key);
    return e ? cloneAction(e) : null;
  }

  getActionByToken(token: string): ActionRecord | null {
    const key = this.tokens.get(token);
    if (key === undefined) return null;
    return this.getAction(key);
  }

  updateAction(record: ActionRecord): void {
    const prev = this.actions.get(record.idempotency_key);
    if (prev?.approval_token && prev.approval_token !== record.approval_token) {
      this.tokens.delete(prev.approval_token);
    }
    const stored = cloneAction(record);
    this.actions.set(stored.idempotency_key, stored);
    if (stored.approval_token) this.tokens.set(stored.approval_token, stored.idempotency_key);
  }

  listActions(filter: ActionFilter = {}): ActionRecord[] {
    let rows = [...this.actions.values()].map(cloneAction);
    if (filter.runId !== undefined) rows = rows.filter((r) => r.run_id === filter.runId);
    if (filter.day !== undefined) rows = rows.filter((r) => r.day === filter.day);
    if (filter.status !== undefined) rows = rows.filter((r) => r.status === filter.status);
    rows.sort((a, b) => (a.created_at < b.created_at ? -1 : a.created_at > b.created_at ? 1 : 0));
    return rows;
  }

  reservedCents(filter: { runId?: string; day?: string; excludeKey?: string } = {}): number {
    let total = 0;
    for (const r of this.listActions({ runId: filter.runId, day: filter.day })) {
      if (filter.excludeKey && r.idempotency_key === filter.excludeKey) continue;
      if (RESERVED_STATUSES.has(r.status)) total += r.amount_cents;
    }
    return total;
  }

  appendReceipt(receipt: Receipt): void {
    this.receipts.push(cloneReceipt(receipt));
  }

  listReceipts(): Receipt[] {
    return this.receipts.map(cloneReceipt);
  }

  lastReceiptHash(): string {
    return this.receipts.length ? this.receipts[this.receipts.length - 1]!.receipt_hash : GENESIS_HASH;
  }

  getMeta(key: string): string | null {
    return this.meta.get(key) ?? null;
  }

  setMeta(key: string, value: string): void {
    this.meta.set(key, value);
  }

  /** Test helper: overwrite a stored receipt without recomputing hashes. */
  tamperReceiptPayload(seq: number, payload: Record<string, unknown>): void {
    this.receipts[seq - 1] = payload as unknown as Receipt;
  }

  close(): void {}
}

const SCHEMA = `
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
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
`;

interface Stmt {
  run(...params: unknown[]): unknown;
  get(...params: unknown[]): unknown;
  all(...params: unknown[]): unknown[];
}
interface Db {
  exec(sql: string): void;
  prepare(sql: string): Stmt;
  close(): void;
}

const require = createRequire(import.meta.url);

/** Which SQLite driver backs SQLiteStore: built-in node:sqlite (Node 22.13+) or better-sqlite3. */
export let sqliteDriver: "node:sqlite" | "better-sqlite3" | null = null;

function openDb(path: string): Db {
  try {
    const mod = require("node:sqlite") as { DatabaseSync: new (p: string) => Db };
    sqliteDriver = "node:sqlite";
    return new mod.DatabaseSync(path);
  } catch {
    // fall through
  }
  try {
    const Better = require("better-sqlite3") as new (p: string, o?: unknown) => Db;
    sqliteDriver = "better-sqlite3";
    return new Better(path, { timeout: 30000 });
  } catch (err) {
    throw new Error(
      "No SQLite driver available: use Node 22.13+ (built-in node:sqlite) or install better-sqlite3 " +
        "(npm install better-sqlite3). " + String(err),
    );
  }
}

/** Stable JSON with sorted keys, like Python json.dumps(sort_keys=True). */
function sortedJson(value: unknown): string {
  return JSON.stringify(value, (_k, v) => {
    if (v && typeof v === "object" && !Array.isArray(v)) {
      const out: Record<string, unknown> = {};
      for (const k of Object.keys(v).sort()) out[k] = (v as Record<string, unknown>)[k];
      return out;
    }
    return v;
  });
}

const ACTION_COLUMNS = [
  "idempotency_key", "action_type", "target_id", "amount_cents", "currency", "intent_key", "status",
  "run_id", "agent_id", "tool_name", "inputs_hash", "result_json", "error", "approval_token",
  "approver", "reject_reason", "created_at", "updated_at", "day",
] as const;

function rowToAction(row: Record<string, unknown>): ActionRecord {
  const out: Record<string, unknown> = {};
  for (const c of ACTION_COLUMNS) out[c] = row[c] ?? null;
  out.amount_cents = Number(row.amount_cents);
  return out as unknown as ActionRecord;
}

/** SQLite-backed ledger, schema-compatible with the Python package. Uses BEGIN IMMEDIATE. */
export class SQLiteStore implements LedgerStore {
  readonly path: string;
  readonly driver: "node:sqlite" | "better-sqlite3";
  private db: Db;

  constructor(path: string) {
    this.path = path;
    if (path !== ":memory:") mkdirSync(dirname(path) || ".", { recursive: true });
    this.db = openDb(path);
    this.driver = sqliteDriver!;
    this.db.exec("PRAGMA journal_mode=WAL");
    this.db.exec("PRAGMA foreign_keys=ON");
    this.db.exec("PRAGMA busy_timeout=30000");
    this.db.exec(SCHEMA);
  }

  private tx<T>(fn: () => T): T {
    this.db.exec("BEGIN IMMEDIATE");
    try {
      const out = fn();
      this.db.exec("COMMIT");
      return out;
    } catch (err) {
      try {
        this.db.exec("ROLLBACK");
      } catch {
        /* ignore */
      }
      throw err;
    }
  }

  claimAction(record: ActionRecord): ActionRecord | null {
    return this.tx(() => {
      const row = this.db
        .prepare("SELECT * FROM actions WHERE idempotency_key = ?")
        .get(record.idempotency_key) as Record<string, unknown> | undefined;
      if (row) return rowToAction(row);
      this.db
        .prepare(
          `INSERT INTO actions (${ACTION_COLUMNS.join(", ")}) VALUES (${ACTION_COLUMNS.map(() => "?").join(", ")})`,
        )
        .run(...ACTION_COLUMNS.map((c) => record[c] ?? null));
      return null;
    });
  }

  getAction(key: string): ActionRecord | null {
    const row = this.db.prepare("SELECT * FROM actions WHERE idempotency_key = ?").get(key) as
      | Record<string, unknown>
      | undefined;
    return row ? rowToAction(row) : null;
  }

  getActionByToken(token: string): ActionRecord | null {
    const row = this.db.prepare("SELECT * FROM actions WHERE approval_token = ?").get(token) as
      | Record<string, unknown>
      | undefined;
    return row ? rowToAction(row) : null;
  }

  updateAction(record: ActionRecord): void {
    this.tx(() => {
      this.db
        .prepare(
          `UPDATE actions SET status = ?, result_json = ?, error = ?, approval_token = ?, approver = ?,
             reject_reason = ?, updated_at = ?, tool_name = ?, inputs_hash = ? WHERE idempotency_key = ?`,
        )
        .run(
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
        );
    });
  }

  listActions(filter: ActionFilter = {}): ActionRecord[] {
    const clauses: string[] = [];
    const params: string[] = [];
    if (filter.runId !== undefined) (clauses.push("run_id = ?"), params.push(filter.runId));
    if (filter.day !== undefined) (clauses.push("day = ?"), params.push(filter.day));
    if (filter.status !== undefined) (clauses.push("status = ?"), params.push(filter.status));
    const where = clauses.length ? `WHERE ${clauses.join(" AND ")}` : "";
    const rows = this.db.prepare(`SELECT * FROM actions ${where} ORDER BY created_at ASC`).all(...params);
    return (rows as Record<string, unknown>[]).map(rowToAction);
  }

  reservedCents(filter: { runId?: string; day?: string; excludeKey?: string } = {}): number {
    const statuses = [...RESERVED_STATUSES];
    const clauses = [`status IN (${statuses.map(() => "?").join(",")})`];
    const params: string[] = [...statuses];
    if (filter.runId !== undefined) (clauses.push("run_id = ?"), params.push(filter.runId));
    if (filter.day !== undefined) (clauses.push("day = ?"), params.push(filter.day));
    if (filter.excludeKey !== undefined) (clauses.push("idempotency_key != ?"), params.push(filter.excludeKey));
    const row = this.db
      .prepare(`SELECT COALESCE(SUM(amount_cents), 0) AS total FROM actions WHERE ${clauses.join(" AND ")}`)
      .get(...params) as { total: number | bigint } | undefined;
    return Number(row?.total ?? 0);
  }

  appendReceipt(receipt: Receipt): void {
    this.tx(() => {
      this.db
        .prepare(
          "INSERT INTO receipts (receipt_id, payload_json, receipt_hash, previous_receipt_hash, hmac) VALUES (?, ?, ?, ?, ?)",
        )
        .run(
          receipt.receipt_id,
          sortedJson(receipt),
          receipt.receipt_hash,
          receipt.previous_receipt_hash,
          receipt.hmac,
        );
    });
  }

  listReceipts(): Receipt[] {
    const rows = this.db.prepare("SELECT payload_json FROM receipts ORDER BY seq ASC").all() as {
      payload_json: string;
    }[];
    return rows.map((r) => JSON.parse(r.payload_json) as Receipt);
  }

  lastReceiptHash(): string {
    const row = this.db.prepare("SELECT receipt_hash FROM receipts ORDER BY seq DESC LIMIT 1").get() as
      | { receipt_hash: string }
      | undefined;
    return row ? String(row.receipt_hash) : GENESIS_HASH;
  }

  getMeta(key: string): string | null {
    const row = this.db.prepare("SELECT value FROM meta WHERE key = ?").get(key) as { value: string } | undefined;
    return row ? String(row.value) : null;
  }

  setMeta(key: string, value: string): void {
    this.db
      .prepare("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value")
      .run(key, value);
  }

  /** Test helper: overwrite a stored receipt without recomputing hashes. */
  tamperReceiptPayload(seq: number, payload: Record<string, unknown>): void {
    this.db.prepare("UPDATE receipts SET payload_json = ? WHERE seq = ?").run(sortedJson(payload), seq);
  }

  close(): void {
    this.db.close();
  }
}

export const DEFAULT_DB_PATH = join(".agent-pay-guard", "ledger.sqlite");

export function openStore(path?: string | null, store?: LedgerStore | null): LedgerStore {
  if (store) return store;
  return new SQLiteStore(path ?? DEFAULT_DB_PATH);
}

export function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** Poll until the action leaves IN_FLIGHT or timeoutMs elapses. */
export async function waitForTerminal(
  store: LedgerStore,
  key: string,
  timeoutMs: number,
  pollMs = 10,
): Promise<ActionRecord | null> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const record = store.getAction(key);
    if (record === null) return null;
    if (record.status !== "IN_FLIGHT") return record;
    await sleep(pollMs);
  }
  return store.getAction(key);
}
