/** Typed records stored by the ledger and returned by policy checks. */

export type ActionStatus =
  | "IN_FLIGHT"
  | "IN_DOUBT"
  | "COMPLETED"
  | "FAILED"
  | "PENDING_APPROVAL"
  | "APPROVED"
  | "REJECTED"
  | "BLOCKED";

export type PolicyDecision =
  | "ALLOW"
  | "DEDUPLICATED"
  | "HELD"
  | "BLOCKED"
  | "APPROVED"
  | "REJECTED"
  | "IN_DOUBT"
  | "FAILED";

export const RESERVED_STATUSES: ReadonlySet<string> = new Set([
  "IN_FLIGHT",
  "IN_DOUBT",
  "COMPLETED",
  "PENDING_APPROVAL",
  "APPROVED",
]);

export interface SpendPolicyInit {
  maxPerActionCents?: number | null;
  maxPerRunCents?: number | null;
  maxDailyCents?: number | null;
  approvalThresholdCents?: number | null;
  currency?: string;
}

/** Hard caps and the dual-control threshold, all in integer minor units (cents). */
export class SpendPolicy {
  readonly maxPerActionCents: number | null;
  readonly maxPerRunCents: number | null;
  readonly maxDailyCents: number | null;
  readonly approvalThresholdCents: number | null;
  readonly currency: string;

  constructor(init: SpendPolicyInit = {}) {
    const check = (name: string, v: number | null | undefined): number | null => {
      if (v === null || v === undefined) return null;
      if (typeof v !== "number" || !Number.isInteger(v) || v < 0) {
        throw new ValueError(`${name} must be a non-negative integer number of cents`);
      }
      return v;
    };
    this.maxPerActionCents = check("max_per_action_cents", init.maxPerActionCents);
    this.maxPerRunCents = check("max_per_run_cents", init.maxPerRunCents);
    this.maxDailyCents = check("max_daily_cents", init.maxDailyCents);
    this.approvalThresholdCents = check("approval_threshold_cents", init.approvalThresholdCents);
    const currency = (init.currency ?? "USD").toUpperCase();
    if (currency.length !== 3 || !/^[A-Za-z]+$/.test(currency)) {
      throw new ValueError("currency must be a 3-letter ISO 4217 code");
    }
    this.currency = currency;
  }
}

/** Mirrors Python's ValueError for invalid configuration values. */
export class ValueError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ValueError";
  }
}

/** One row in the idempotency ledger (snake_case keys, as stored by Python). */
export interface ActionRecord {
  idempotency_key: string;
  action_type: string;
  target_id: string;
  amount_cents: number;
  currency: string;
  intent_key: string;
  status: ActionStatus;
  run_id: string;
  agent_id: string;
  tool_name: string;
  inputs_hash: string;
  created_at: string;
  updated_at: string;
  day: string;
  result_json: string | null;
  error: string | null;
  approval_token: string | null;
  approver: string | null;
  reject_reason: string | null;
}

/** Tamper-evident, hash-chained record of a policy decision. */
export interface Receipt {
  receipt_id: string;
  timestamp: string;
  agent_id: string;
  run_id: string;
  tool_name: string;
  action_type: string;
  target_id: string;
  amount_cents: number;
  currency: string;
  inputs_hash: string;
  policy_decision: PolicyDecision;
  idempotency_key: string;
  previous_receipt_hash: string;
  intent_key: string;
  detail: string;
  receipt_hash: string;
  hmac: string;
}

export function receiptBody(r: Receipt): Record<string, unknown> {
  const { receipt_hash: _h, hmac: _m, ...body } = r;
  return body;
}

export function cloneAction(r: ActionRecord): ActionRecord {
  return { ...r };
}

/** Result of walking the signed receipt chain. */
export class LedgerVerification {
  readonly status: "VALID" | "TAMPERED" | "EMPTY";
  readonly receiptCount: number;
  readonly errors: string[];
  constructor(status: "VALID" | "TAMPERED" | "EMPTY", receiptCount: number, errors: string[] = []) {
    this.status = status;
    this.receiptCount = receiptCount;
    this.errors = errors;
  }
  get ok(): boolean {
    return this.status === "VALID" || this.status === "EMPTY";
  }
  toString(): string {
    return this.status;
  }
  toJSON(): { status: string; receipt_count: number; errors: string[] } {
    return { status: this.status, receipt_count: this.receiptCount, errors: this.errors };
  }
}
