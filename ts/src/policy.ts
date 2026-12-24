/** Pre-execution spend and velocity cap checks. */

import { SpendCapExceeded } from "./exceptions.js";
import type { SpendPolicy } from "./models.js";
import type { LedgerStore } from "./store.js";

/** Reject a single action that exceeds the per-action ceiling. */
export function enforceActionCap(policy: SpendPolicy, amountCents: number): void {
  if (policy.maxPerActionCents !== null && amountCents > policy.maxPerActionCents) {
    throw new SpendCapExceeded(
      `action amount ${amountCents} cents exceeds max_per_action_cents ${policy.maxPerActionCents}`,
      { capName: "max_per_action_cents", limitCents: policy.maxPerActionCents, attemptedCents: amountCents, consumedCents: 0 },
    );
  }
}

/**
 * Raise SpendCapExceeded if amountCents would breach any configured cap. Amounts already
 * reserved by in-flight, in-doubt, held, approved, or completed actions count toward totals.
 */
export function enforceCaps(opts: {
  policy: SpendPolicy;
  store: LedgerStore;
  amountCents: number;
  runId: string;
  day: string;
  excludeKey?: string | null;
}): void {
  const { policy, store, amountCents, runId, day } = opts;
  const excludeKey = opts.excludeKey ?? undefined;
  enforceActionCap(policy, amountCents);
  if (policy.maxPerRunCents !== null) {
    const consumed = store.reservedCents({ runId, excludeKey });
    if (consumed + amountCents > policy.maxPerRunCents) {
      throw new SpendCapExceeded(
        `run spend ${consumed + amountCents} cents would exceed max_per_run_cents ${policy.maxPerRunCents}`,
        { capName: "max_per_run_cents", limitCents: policy.maxPerRunCents, attemptedCents: amountCents, consumedCents: consumed },
      );
    }
  }
  if (policy.maxDailyCents !== null) {
    const consumed = store.reservedCents({ day, excludeKey });
    if (consumed + amountCents > policy.maxDailyCents) {
      throw new SpendCapExceeded(
        `daily spend ${consumed + amountCents} cents would exceed max_daily_cents ${policy.maxDailyCents}`,
        { capName: "max_daily_cents", limitCents: policy.maxDailyCents, attemptedCents: amountCents, consumedCents: consumed },
      );
    }
  }
}

export function requiresApproval(policy: SpendPolicy, amountCents: number): boolean {
  return policy.approvalThresholdCents !== null && amountCents > policy.approvalThresholdCents;
}
