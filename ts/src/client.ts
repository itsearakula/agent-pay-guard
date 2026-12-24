/** PayGuard client: the single choke point for money-moving tool calls. */

import { randomBytes } from "node:crypto";
import { chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";
import {
  ActionInFlight,
  ApprovalRejected,
  ApprovalRequired,
  DuplicateActionBlocked,
  PayGuardConfigError,
  SpendCapExceeded,
} from "./exceptions.js";
import { hashInputs, idempotencyKey as makeIdempotencyKey } from "./hashing.js";
import {
  SpendPolicy,
  LedgerVerification,
  type ActionRecord,
  type Receipt,
  type SpendPolicyInit,
} from "./models.js";
import { enforceActionCap, enforceCaps, requiresApproval } from "./policy.js";
import { appendSignedReceipt, utcNowIso, utcToday, uuidHex, verifyStore } from "./receipts.js";
import { DEFAULT_DB_PATH, SQLiteStore, waitForTerminal, type LedgerStore } from "./store.js";

export type DuplicatePolicy = "return_cached" | "raise";

/** Context passed to the guarded function so it can forward the ledger key downstream. */
export interface GuardContext {
  idempotencyKey: string;
}

export type GuardedFn<T> = (ctx: GuardContext) => T | Promise<T>;

export interface PayGuardOptions {
  /** SQLite ledger path. Ignored when *store* is provided. Defaults to .agent-pay-guard/ledger.sqlite. */
  dbPath?: string | null;
  /** Optional custom ledger store (e.g. new MemoryStore()). */
  store?: LedgerStore | null;
  policy?: SpendPolicy | SpendPolicyInit | null;
  hmacSecret?: string | null;
  agentId?: string;
  runId?: string | null;
  /** return_cached (default) replays the original result on retry; raise throws DuplicateActionBlocked. */
  duplicatePolicy?: DuplicatePolicy;
  /** How long a concurrent duplicate waits for the in-flight execution. Default 5000 ms. */
  inflightWaitMs?: number;
}

export interface ExecuteOptions<T> {
  actionType: string;
  targetId: string;
  amountCents: number;
  intentKey: string;
  fn: GuardedFn<T>;
  currency?: string | null;
  toolName?: string | null;
  inputs?: Record<string, unknown> | null;
  runId?: string | null;
  agentId?: string | null;
}

function isTimeout(exc: unknown): boolean {
  if (exc === null || typeof exc !== "object") return false;
  const e = exc as { name?: unknown; code?: unknown; constructor?: { name?: string } };
  const names = [e.name, e.constructor?.name].filter((n): n is string => typeof n === "string");
  if (names.some((n) => n.toLowerCase().includes("timeout"))) return true;
  return typeof e.code === "string" && ["ETIMEDOUT", "UND_ERR_HEADERS_TIMEOUT", "UND_ERR_BODY_TIMEOUT", "UND_ERR_CONNECT_TIMEOUT"].includes(e.code);
}

export function validateAmount(amountCents: number): number {
  if (typeof amountCents !== "number" || !Number.isInteger(amountCents)) {
    throw new TypeError("amountCents must be an integer number of minor units (cents)");
  }
  if (amountCents < 0) throw new RangeError("amountCents must be >= 0");
  return amountCents;
}

export function validateCurrency(currency: string): string {
  const code = String(currency).toUpperCase();
  if (code.length !== 3 || !/^[A-Za-z]+$/.test(code)) {
    throw new RangeError("currency must be a 3-letter ISO 4217 code");
  }
  return code;
}

function serializeResult(result: unknown): string {
  try {
    const s = JSON.stringify(result ?? null, (_k, v) => (typeof v === "bigint" ? String(v) : v));
    return s ?? "null";
  } catch {
    return JSON.stringify({ _repr: String(result) });
  }
}

function deserializeResult(payload: string | null): unknown {
  if (payload === null) return null;
  return JSON.parse(payload);
}

function sidecarPath(dbPath: string): string {
  return dbPath + ".hmac";
}

function writeSidecar(dbPath: string, secret: string): void {
  const sidecar = sidecarPath(dbPath);
  mkdirSync(dirname(sidecar) || ".", { recursive: true });
  writeFileSync(sidecar, secret + "\n", { encoding: "utf-8", mode: 0o600 });
  try {
    chmodSync(sidecar, 0o600);
  } catch {
    /* ignore */
  }
}

export function loadOrCreateSecret(opts: {
  explicit?: string | null;
  dbPath: string | null;
  store: LedgerStore;
}): string {
  const { explicit, dbPath, store } = opts;
  if (explicit) {
    if (dbPath !== null) writeSidecar(dbPath, explicit);
    return explicit;
  }
  const env = process.env.AGENT_PAY_GUARD_HMAC_SECRET;
  if (env) {
    if (dbPath !== null && !existsSync(sidecarPath(dbPath))) writeSidecar(dbPath, env);
    return env;
  }
  if (dbPath !== null) {
    const sidecar = sidecarPath(dbPath);
    if (existsSync(sidecar)) return readFileSync(sidecar, "utf-8").trim();
    if (store.listReceipts().length) {
      throw new PayGuardConfigError(
        "ledger has receipts but no HMAC secret was provided; set " +
          "AGENT_PAY_GUARD_HMAC_SECRET or keep the .hmac sidecar file",
      );
    }
    const secret = randomBytes(32).toString("hex");
    writeSidecar(dbPath, secret);
    store.setMeta("hmac_sidecar", sidecar);
    return secret;
  }
  const existing = store.getMeta("hmac_secret_ephemeral");
  if (existing) return existing;
  const secret = randomBytes(32).toString("hex");
  store.setMeta("hmac_secret_ephemeral", secret);
  return secret;
}

function tokenUrlSafe(bytes: number): string {
  return randomBytes(bytes).toString("base64url");
}

const RETRY = Symbol("retry");

interface CallCtx {
  toolName: string;
  inputsHash: string;
  runId: string;
  agentId: string;
}

/** Wrap money-moving functions with idempotency, caps, approvals, and receipts. */
export class PayGuard {
  policy: SpendPolicy;
  agentId: string;
  runId: string;
  duplicatePolicy: DuplicatePolicy;
  inflightWaitMs: number;
  store: LedgerStore;
  dbPath: string | null;
  hmacSecret: string;
  private ownsStore: boolean;

  constructor(options: PayGuardOptions = {}) {
    const duplicatePolicy = options.duplicatePolicy ?? "return_cached";
    if (duplicatePolicy !== "return_cached" && duplicatePolicy !== "raise") {
      throw new PayGuardConfigError("duplicatePolicy must be 'return_cached' or 'raise'");
    }
    this.policy = options.policy instanceof SpendPolicy ? options.policy : new SpendPolicy(options.policy ?? {});
    this.agentId = options.agentId ?? "agent";
    this.runId = options.runId ?? `run_${uuidHex().slice(0, 12)}`;
    this.duplicatePolicy = duplicatePolicy;
    this.inflightWaitMs = options.inflightWaitMs ?? 5000;
    this.ownsStore = !options.store;
    if (options.store) {
      this.store = options.store;
      this.dbPath = options.dbPath ?? null;
    } else if (options.dbPath === ":memory:") {
      this.dbPath = null;
      this.store = new SQLiteStore(":memory:");
    } else {
      this.dbPath = options.dbPath ?? DEFAULT_DB_PATH;
      this.store = new SQLiteStore(this.dbPath);
    }
    this.hmacSecret = loadOrCreateSecret({ explicit: options.hmacSecret, dbPath: this.dbPath, store: this.store });
  }

  close(): void {
    if (this.ownsStore) this.store.close();
  }

  newRun(runId?: string | null): string {
    this.runId = runId || `run_${uuidHex().slice(0, 12)}`;
    return this.runId;
  }

  idempotencyKey(p: {
    actionType: string;
    targetId: string;
    amountCents: number;
    currency?: string | null;
    intentKey: string;
  }): string {
    return makeIdempotencyKey({
      actionType: p.actionType,
      targetId: p.targetId,
      amountCents: validateAmount(p.amountCents),
      currency: validateCurrency(p.currency || this.policy.currency),
      intentKey: p.intentKey,
    });
  }

  /** Run *fn* under the guard. Never calls *fn* until policy checks pass. */
  async execute<T>(opts: ExecuteOptions<T>): Promise<T> {
    const amountCents = validateAmount(opts.amountCents);
    const currency = validateCurrency(opts.currency || this.policy.currency);
    const { actionType, targetId, intentKey } = opts;
    if (!actionType || !targetId || !intentKey) {
      throw new RangeError("actionType, targetId, and intentKey are required");
    }
    const tool = opts.toolName || opts.fn.name || "tool";
    const run = opts.runId || this.runId;
    const agent = opts.agentId || this.agentId;
    const inputsDigest = hashInputs(opts.inputs);
    const key = makeIdempotencyKey({ actionType, targetId, amountCents, currency, intentKey });
    const day = utcToday();
    const ctx: CallCtx = { toolName: tool, inputsHash: inputsDigest, runId: run, agentId: agent };

    let record: ActionRecord | null;
    const existing = this.store.getAction(key);
    if (existing !== null) {
      const replay = await this.handleExisting(existing, ctx);
      if (replay !== RETRY) return replay as T;
      record = this.store.getAction(key) ?? existing;
    } else {
      record = null;
    }

    if (record === null || record.status === "FAILED") {
      this.preflightNewOrRetry({
        key, actionType, targetId, amountCents, currency, intentKey, day, existing: record, ...ctx,
      });
      record = this.store.getAction(key)!;
      if (record.status === "PENDING_APPROVAL") {
        throw new ApprovalRequired(
          `${actionType} of ${amountCents} ${currency} to ${targetId} held for approval (token ${record.approval_token})`,
          {
            approvalToken: record.approval_token ?? "",
            idempotencyKey: key,
            amountCents,
            currency,
            actionType,
            targetId,
          },
        );
      }
    } else if (record.status === "IN_DOUBT" || record.status === "APPROVED") {
      try {
        enforceCaps({ policy: this.policy, store: this.store, amountCents, runId: run, day, excludeKey: key });
      } catch (exc) {
        if (exc instanceof SpendCapExceeded) this.markBlocked(record, exc, ctx);
        throw exc;
      }
      record.status = "IN_FLIGHT";
      record.updated_at = utcNowIso();
      record.run_id = run;
      this.store.updateAction(record);
    } else {
      throw new ActionInFlight(`action ${key} is in unexpected status ${record.status}`, { idempotencyKey: key });
    }

    return this.invoke(opts.fn, record, key, ctx);
  }

  /** Release a held action. The caller must re-invoke the tool to execute it. */
  approve(approvalToken: string, opts: { approver: string }): ActionRecord {
    if (!opts.approver) throw new RangeError("approver is required for dual-control release");
    const record = this.store.getActionByToken(approvalToken);
    if (record === null) throw new PayGuardConfigError(`unknown approval token: ${approvalToken}`);
    if (record.status !== "PENDING_APPROVAL") {
      throw new PayGuardConfigError(`token ${approvalToken} is not pending (status=${record.status})`);
    }
    record.status = "APPROVED";
    record.approver = opts.approver;
    record.updated_at = utcNowIso();
    this.store.updateAction(record);
    this.receipt(record, "APPROVED", `approved by ${opts.approver}`, {
      toolName: record.tool_name, inputsHash: record.inputs_hash, runId: record.run_id, agentId: this.agentId,
    });
    return record;
  }

  reject(approvalToken: string, opts: { approver: string; reason?: string }): ActionRecord {
    if (!opts.approver) throw new RangeError("approver is required for dual-control rejection");
    const reason = opts.reason ?? "";
    const record = this.store.getActionByToken(approvalToken);
    if (record === null) throw new PayGuardConfigError(`unknown approval token: ${approvalToken}`);
    if (record.status !== "PENDING_APPROVAL") {
      throw new PayGuardConfigError(`token ${approvalToken} is not pending (status=${record.status})`);
    }
    record.status = "REJECTED";
    record.approver = opts.approver;
    record.reject_reason = reason;
    record.updated_at = utcNowIso();
    this.store.updateAction(record);
    this.receipt(record, "REJECTED", `rejected by ${opts.approver}: ${reason}`.trim(), {
      toolName: record.tool_name, inputsHash: record.inputs_hash, runId: record.run_id, agentId: this.agentId,
    });
    return record;
  }

  pending(): ActionRecord[] {
    return this.store.listActions({ status: "PENDING_APPROVAL" });
  }

  receipts(): Receipt[] {
    return this.store.listReceipts();
  }

  verifyLedger(): LedgerVerification {
    return verifyStore(this.store, this.hmacSecret);
  }

  private receipt(
    r: Pick<ActionRecord, "action_type" | "target_id" | "amount_cents" | "currency" | "idempotency_key" | "intent_key">,
    decision: Parameters<typeof appendSignedReceipt>[0]["policyDecision"],
    detail: string,
    ctx: CallCtx,
  ): void {
    appendSignedReceipt({
      store: this.store,
      secret: this.hmacSecret,
      agentId: ctx.agentId,
      runId: ctx.runId,
      toolName: ctx.toolName,
      actionType: r.action_type,
      targetId: r.target_id,
      amountCents: r.amount_cents,
      currency: r.currency,
      inputsHash: ctx.inputsHash,
      policyDecision: decision,
      idempotencyKey: r.idempotency_key,
      intentKey: r.intent_key,
      detail,
    });
  }

  private async handleExisting(existing: ActionRecord, ctx: CallCtx): Promise<unknown> {
    const status = existing.status;
    if (status === "COMPLETED") {
      const cached = deserializeResult(existing.result_json);
      this.receipt(existing, "DEDUPLICATED", "replayed cached result", ctx);
      if (this.duplicatePolicy === "raise") {
        throw new DuplicateActionBlocked(`duplicate action blocked for key ${existing.idempotency_key}`, {
          idempotencyKey: existing.idempotency_key,
          cachedResult: cached,
        });
      }
      return cached;
    }
    if (status === "PENDING_APPROVAL") {
      this.receipt(existing, "HELD", `still pending approval token=${existing.approval_token}`, ctx);
      throw new ApprovalRequired(
        `${existing.action_type} of ${existing.amount_cents} ${existing.currency} held for approval (token ${existing.approval_token})`,
        {
          approvalToken: existing.approval_token ?? "",
          idempotencyKey: existing.idempotency_key,
          amountCents: existing.amount_cents,
          currency: existing.currency,
          actionType: existing.action_type,
          targetId: existing.target_id,
        },
      );
    }
    if (status === "REJECTED") {
      this.receipt(existing, "REJECTED", existing.reject_reason || "rejected", ctx);
      throw new ApprovalRejected(`action ${existing.idempotency_key} was rejected`, {
        approvalToken: existing.approval_token ?? "",
        reason: existing.reject_reason,
      });
    }
    if (status === "BLOCKED") {
      this.receipt(existing, "BLOCKED", existing.error || "previously blocked", ctx);
      throw new SpendCapExceeded(existing.error || "action previously blocked by spend cap", {
        capName: "previous_block",
        limitCents: 0,
        attemptedCents: existing.amount_cents,
        consumedCents: 0,
      });
    }
    if (status === "IN_FLIGHT") {
      const waited = await waitForTerminal(this.store, existing.idempotency_key, this.inflightWaitMs);
      if (waited === null) {
        throw new ActionInFlight(`action ${existing.idempotency_key} disappeared while waiting`, {
          idempotencyKey: existing.idempotency_key,
        });
      }
      if (waited.status === "IN_FLIGHT") {
        throw new ActionInFlight(`action ${existing.idempotency_key} is still in flight`, {
          idempotencyKey: existing.idempotency_key,
        });
      }
      return this.handleExisting(waited, ctx);
    }
    if (status === "IN_DOUBT" || status === "FAILED" || status === "APPROVED") return RETRY;
    throw new ActionInFlight(`action ${existing.idempotency_key} has unsupported status ${status}`, {
      idempotencyKey: existing.idempotency_key,
    });
  }

  private preflightNewOrRetry(p: {
    key: string;
    actionType: string;
    targetId: string;
    amountCents: number;
    currency: string;
    intentKey: string;
    day: string;
    existing: ActionRecord | null;
    toolName: string;
    inputsHash: string;
    runId: string;
    agentId: string;
  }): void {
    const now = utcNowIso();
    const { key, existing } = p;
    const ctx: CallCtx = p;
    const base = (): ActionRecord =>
      existing ?? {
        idempotency_key: key,
        action_type: p.actionType,
        target_id: p.targetId,
        amount_cents: p.amountCents,
        currency: p.currency,
        intent_key: p.intentKey,
        status: "IN_FLIGHT",
        run_id: p.runId,
        agent_id: p.agentId,
        tool_name: p.toolName,
        inputs_hash: p.inputsHash,
        created_at: now,
        updated_at: now,
        day: p.day,
        result_json: null,
        error: null,
        approval_token: null,
        approver: null,
        reject_reason: null,
      };

    const block = (exc: SpendCapExceeded): never => {
      const blocked = base();
      blocked.status = "BLOCKED";
      blocked.error = exc.message;
      blocked.updated_at = now;
      if (existing === null) {
        if (this.store.claimAction(blocked) !== null) {
          throw new ActionInFlight(`concurrent claim for ${key}`, { idempotencyKey: key });
        }
      } else {
        this.store.updateAction(blocked);
      }
      this.receipt(blocked, "BLOCKED", exc.message, ctx);
      throw exc;
    };

    try {
      enforceActionCap(this.policy, p.amountCents);
    } catch (exc) {
      if (exc instanceof SpendCapExceeded) block(exc);
      throw exc;
    }

    if (requiresApproval(this.policy, p.amountCents) && (existing === null || existing.status !== "APPROVED")) {
      const token = `appr_${tokenUrlSafe(16)}`;
      const held = base();
      held.status = "PENDING_APPROVAL";
      held.approval_token = held.approval_token || token;
      held.updated_at = now;
      if (existing === null) {
        if (this.store.claimAction(held) !== null) {
          throw new ActionInFlight(`concurrent claim for ${key}`, { idempotencyKey: key });
        }
      } else {
        this.store.updateAction(held);
      }
      this.receipt(held, "HELD", `approval token ${held.approval_token}`, ctx);
      return;
    }

    try {
      enforceCaps({
        policy: this.policy,
        store: this.store,
        amountCents: p.amountCents,
        runId: p.runId,
        day: p.day,
        excludeKey: existing !== null ? key : null,
      });
    } catch (exc) {
      if (exc instanceof SpendCapExceeded) block(exc);
      throw exc;
    }

    const inflight = base();
    inflight.status = "IN_FLIGHT";
    inflight.updated_at = now;
    inflight.error = null;
    if (existing === null) {
      if (this.store.claimAction(inflight) !== null) {
        throw new ActionInFlight(`concurrent claim for ${key}`, { idempotencyKey: key });
      }
    } else {
      this.store.updateAction(inflight);
    }
  }

  private markBlocked(record: ActionRecord, exc: SpendCapExceeded, ctx: CallCtx): void {
    record.status = "BLOCKED";
    record.error = exc.message;
    record.updated_at = utcNowIso();
    this.store.updateAction(record);
    this.receipt(record, "BLOCKED", exc.message, ctx);
  }

  private async invoke<T>(fn: GuardedFn<T>, record: ActionRecord, key: string, ctx: CallCtx): Promise<T> {
    let result: T;
    try {
      result = await fn({ idempotencyKey: key });
    } catch (exc) {
      const timeout = isTimeout(exc);
      record.status = timeout ? "IN_DOUBT" : "FAILED";
      const name = exc instanceof Error ? exc.constructor.name : typeof exc;
      const msg = exc instanceof Error ? exc.message : String(exc);
      record.error = `${name}: ${msg}`;
      record.updated_at = utcNowIso();
      this.store.updateAction(record);
      this.receipt(record, timeout ? "IN_DOUBT" : "FAILED", record.error, ctx);
      throw exc;
    }
    record.status = "COMPLETED";
    record.result_json = serializeResult(result);
    record.error = null;
    record.updated_at = utcNowIso();
    this.store.updateAction(record);
    this.receipt(record, "ALLOW", "executed", ctx);
    return result;
  }
}

let defaultGuard: PayGuard | null = null;

/** Install a process-wide default PayGuard used by payGuard() wrappers. */
export function configure(options: PayGuardOptions = {}): PayGuard {
  if (defaultGuard !== null) defaultGuard.close();
  defaultGuard = new PayGuard(options);
  return defaultGuard;
}

export function getDefaultGuard(): PayGuard {
  if (defaultGuard === null) {
    throw new PayGuardConfigError("no default PayGuard configured; pass guard or call configure()");
  }
  return defaultGuard;
}

/** Verify the signed receipt chain for a ledger database or store. */
export function verifyLedger(
  dbPath?: string | null,
  opts: { store?: LedgerStore | null; hmacSecret?: string | null } = {},
): LedgerVerification {
  let owns = false;
  let store: LedgerStore;
  let path: string | null;
  if (!opts.store) {
    path = dbPath ?? DEFAULT_DB_PATH;
    store = new SQLiteStore(path);
    owns = true;
  } else {
    store = opts.store;
    path = dbPath ?? null;
  }
  try {
    const secret = loadOrCreateSecret({ explicit: opts.hmacSecret, dbPath: path, store });
    return verifyStore(store, secret);
  } finally {
    if (owns) store.close();
  }
}
