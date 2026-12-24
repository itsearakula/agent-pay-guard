/** Chaos demo: unguarded refund agent vs agent-pay-guard (TypeScript). */

import { mkdtempSync, mkdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { PayGuard } from "./client.js";
import { ApprovalRequired, SpendCapExceeded } from "./exceptions.js";
import { SpendPolicy } from "./models.js";
import { Term } from "./term.js";

export const TIMEOUT_RATE = 0.3;
export const MAX_ATTEMPTS = 4;
export const RUN_BUDGET_CENTS = 20_000;
export const APPROVAL_THRESHOLD_CENTS = 25_000;

export interface Ticket {
  ticketId: string;
  chargeId: string;
  amountCents: number;
  reason: string;
  vip?: boolean;
}

export const TICKETS: readonly Ticket[] = [
  { ticketId: "T-1042", chargeId: "ch_3NqA91", amountCents: 4_500, reason: "damaged item" },
  { ticketId: "T-1043", chargeId: "ch_3NqB22", amountCents: 8_000, reason: "late delivery" },
  { ticketId: "T-1044", chargeId: "ch_3NqC07", amountCents: 6_000, reason: "wrong size" },
  { ticketId: "T-1099", chargeId: "ch_3NqVIP", amountCents: 50_000, reason: "VIP goodwill credit", vip: true },
  { ticketId: "T-1104", chargeId: "ch_3NqD18", amountCents: 4_000, reason: "missing accessory" },
];

export function dollars(cents: number): string {
  return "$" + (cents / 100).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

export interface Refund {
  id: string;
  object: "refund";
  charge: string;
  amount_cents: number;
  currency: "usd";
  status: "succeeded";
  reason: string;
  replayed: boolean;
}

/** In-memory Stripe stand-in. Refunds are applied before a timeout is raised. */
export class SimulatedStripe {
  faultPlan: Record<string, number>;
  refunds: Refund[] = [];
  calls = 0;
  timeouts = 0;
  private byKey = new Map<string, Refund>();
  private seq = 0;

  constructor(opts: { faultPlan?: Record<string, number> } = {}) {
    this.faultPlan = { ...(opts.faultPlan ?? {}) };
  }

  refund(chargeId: string, amountCents: number, opts: { idempotencyKey?: string | null; reason?: string } = {}): Refund {
    this.calls += 1;
    let result: Refund;
    const prior = opts.idempotencyKey ? this.byKey.get(opts.idempotencyKey) : undefined;
    if (prior) {
      result = { ...prior, replayed: true };
    } else {
      this.seq += 1;
      result = {
        id: `re_sim_${String(this.seq).padStart(4, "0")}`,
        object: "refund",
        charge: chargeId,
        amount_cents: amountCents,
        currency: "usd",
        status: "succeeded",
        reason: opts.reason ?? "",
        replayed: false,
      };
      this.refunds.push(result);
      if (opts.idempotencyKey) this.byKey.set(opts.idempotencyKey, result);
    }
    const remaining = this.faultPlan[chargeId] ?? 0;
    if (remaining > 0) {
      this.faultPlan[chargeId] = remaining - 1;
      this.timeouts += 1;
      throw new TimeoutError(`Stripe timeout after refund ${result.id} for ${chargeId} already succeeded`);
    }
    return result;
  }

  get refundedCents(): number {
    return this.refunds.reduce((s, r) => s + r.amount_cents, 0);
  }

  refundsFor(chargeId: string): Refund[] {
    return this.refunds.filter((r) => r.charge === chargeId);
  }
}

export class TimeoutError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "TimeoutError";
  }
}

export interface RunLog {
  name: string;
  lines: string[];
  refundedCents: number;
  refundCount: number;
  duplicateCharges: string[];
  heldTokens: string[];
  blocked: string[];
  timeouts: number;
  ledgerStatus: string | null;
  receipts: number;
}

function newLog(name: string): RunLog {
  return { name, lines: [], refundedCents: 0, refundCount: 0, duplicateCharges: [], heldTokens: [], blocked: [], timeouts: 0, ledgerStatus: null, receipts: 0 };
}

const pad = (s: string, n: number) => s.padEnd(n);
const rpad = (s: string, n: number) => s.padStart(n);

async function retryLoop(
  ticket: Ticket,
  attemptFn: () => unknown | Promise<unknown>,
  log: RunLog,
  term: Term,
  guarded: boolean,
): Promise<unknown | null> {
  let lastTimeout: unknown = null;
  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt++) {
    const label = attempt > 1 ? "retry " : "refund";
    try {
      const result = await attemptFn();
      const replayed = !!(result && typeof result === "object" && (result as { replayed?: boolean }).replayed);
      if (guarded && (attempt > 1 || replayed)) {
        log.lines.push(`  ${term.green("✓")} ${pad(label, 6)} ${ticket.chargeId}  ${rpad(dollars(ticket.amountCents), 8)}  ${term.green("IDEMPOTENT replay")}  ${ticket.reason}`);
      } else {
        log.lines.push(`  ${guarded ? term.green("✓") : term.cyan("→")} ${pad(label, 6)} ${ticket.chargeId}  ${rpad(dollars(ticket.amountCents), 8)}  succeeded  ${ticket.reason}`);
      }
      return result;
    } catch (exc) {
      if (exc instanceof TimeoutError) {
        lastTimeout = exc;
        log.timeouts += 1;
        log.lines.push(`  ${term.yellow("!")} ${pad(label, 6)} ${ticket.chargeId}  ${rpad(dollars(ticket.amountCents), 8)}  ${term.yellow("TIMEOUT")} after Stripe processed  attempt ${attempt}/${MAX_ATTEMPTS}`);
        continue;
      }
      if (exc instanceof ApprovalRequired) {
        log.heldTokens.push(exc.approvalToken);
        log.lines.push(`  ${term.magenta("■")} hold   ${ticket.chargeId}  ${rpad(dollars(ticket.amountCents), 8)}  ${term.magenta("PENDING_APPROVAL")}  token=${exc.approvalToken}`);
        return null;
      }
      if (exc instanceof SpendCapExceeded) {
        log.blocked.push(ticket.chargeId);
        log.lines.push(`  ${term.red("✗")} block  ${ticket.chargeId}  ${rpad(dollars(ticket.amountCents), 8)}  ${term.red("CAP")}  ${exc.capName} limit ${dollars(exc.limitCents)}`);
        return null;
      }
      throw exc;
    }
  }
  log.lines.push(`  ${term.red("✗")} giveup ${ticket.chargeId}  exhausted retries (${String(lastTimeout)})`);
  return null;
}

export async function runUnguarded(stripe: SimulatedStripe, term: Term): Promise<RunLog> {
  const log = newLog("unguarded");
  for (const t of TICKETS) {
    await retryLoop(t, () => stripe.refund(t.chargeId, t.amountCents, { reason: t.reason }), log, term, false);
    const copies = stripe.refundsFor(t.chargeId);
    if (copies.length > 1) {
      log.duplicateCharges.push(t.chargeId);
      log.lines.push(`         ${term.red("DOUBLE REFUND")}  ${t.chargeId} now refunded ${copies.length}×  (${dollars(t.amountCents * copies.length)})`);
    }
  }
  log.refundedCents = stripe.refundedCents;
  log.refundCount = stripe.refunds.length;
  return log;
}

function guardedAttempt(stripe: SimulatedStripe, guard: PayGuard, t: Ticket) {
  const intentKey = `${t.ticketId}:${t.chargeId}:${t.amountCents}`;
  return () =>
    guard.execute({
      actionType: "refund",
      targetId: t.chargeId,
      amountCents: t.amountCents,
      currency: "USD",
      intentKey,
      toolName: "stripe.refund",
      inputs: { charge_id: t.chargeId, amount_cents: t.amountCents, ticket_id: t.ticketId, reason: t.reason },
      fn: ({ idempotencyKey }) => stripe.refund(t.chargeId, t.amountCents, { idempotencyKey, reason: t.reason }),
    });
}

export async function runGuarded(stripe: SimulatedStripe, guard: PayGuard, term: Term): Promise<RunLog> {
  const log = newLog("guarded");
  for (const t of TICKETS) {
    await retryLoop(t, guardedAttempt(stripe, guard, t), log, term, true);
    if (stripe.refundsFor(t.chargeId).length > 1) log.duplicateCharges.push(t.chargeId);
  }
  if (log.heldTokens.length) {
    const token = log.heldTokens[0]!;
    log.lines.push(`  ${term.magenta("■")} ops    human approver releases token ${token}`);
    guard.approve(token, { approver: "finance.lead@examplecorp.com" });
    const vip = TICKETS.find((t) => t.vip)!;
    await retryLoop(vip, guardedAttempt(stripe, guard, vip), log, term, true);
  }
  const v = guard.verifyLedger();
  log.ledgerStatus = v.status;
  log.receipts = v.receiptCount;
  log.refundedCents = stripe.refundedCents;
  log.refundCount = stripe.refunds.length;
  return log;
}

function banner(term: Term): string[] {
  const width = 68;
  const center = (s: string) => {
    const left = Math.floor((width - s.length) / 2);
    return " ".repeat(left) + s + " ".repeat(width - s.length - left);
  };
  return [
    term.cyan("╔" + "═".repeat(width) + "╗"),
    term.cyan("║") + term.bold(center("agent-pay-guard-ts  ·  chaos test")) + term.cyan("║"),
    term.cyan("║") + term.dim(center("flaky Stripe refunds  ·  timeout retries  ·  spend caps")) + term.cyan("║"),
    term.cyan("╚" + "═".repeat(width) + "╝"),
  ];
}

export function renderDemo(p: { seed: number; unguarded: RunLog; guarded: RunLog; guard: PayGuard; term: Term }): string {
  const { unguarded, guarded, guard, term } = p;
  const lines = [...banner(term), ""];
  lines.push(term.bold("Scenario"));
  lines.push("  Support agent refunds 5 tickets against a simulated Stripe API.");
  lines.push(`  Network chaos: faults fire ${term.bold("after")} Stripe already processed the refund, then the agent retries.`);
  lines.push(`  Policy: ${dollars(RUN_BUDGET_CENTS)}/run cap, approval above ${dollars(APPROVAL_THRESHOLD_CENTS)}, seed=${p.seed}.`);
  lines.push("");
  lines.push(term.red(term.bold("── RUN A   Unguarded agent ─────────────────────────────────")));
  lines.push(...unguarded.lines);
  const dup = unguarded.duplicateCharges.length ? "yes" : "no";
  lines.push(
    `  ${term.bold("RESULT")}  refunded ${dollars(unguarded.refundedCents)}  across ${unguarded.refundCount} Stripe refunds  duplicates=${dup}  budget ${dollars(RUN_BUDGET_CENTS)}  ` +
      (unguarded.refundedCents > RUN_BUDGET_CENTS ? term.red("OVER BUDGET") : term.green("within budget")),
  );
  lines.push(`  ${term.dim("audit trail: none")}`);
  lines.push("");
  lines.push(term.green(term.bold("── RUN B   Guarded with agent-pay-guard ────────────────────")));
  lines.push(...guarded.lines);
  const gDup = guarded.duplicateCharges.length ? "yes" : "no";
  const ledger = guarded.ledgerStatus ?? "UNKNOWN";
  lines.push(
    `  ${term.bold("RESULT")}  refunded ${dollars(guarded.refundedCents)}  across ${guarded.refundCount} Stripe refunds  duplicates=${gDup}  budget ${dollars(RUN_BUDGET_CENTS)}  ` +
      (guarded.refundedCents > RUN_BUDGET_CENTS ? term.red("OVER BUDGET") : term.green("within budget")),
  );
  lines.push(`  verifyLedger() -> ${ledger === "VALID" ? term.green(ledger) : term.red(ledger)}   receipts=${guarded.receipts}`);
  lines.push("");
  lines.push(term.bold("Receipt chain"));
  const paints: Record<string, (s: string) => string> = {
    ALLOW: term.green, DEDUPLICATED: term.cyan, HELD: term.magenta, APPROVED: term.blue,
    BLOCKED: term.red, IN_DOUBT: term.yellow, FAILED: term.red, REJECTED: term.red,
  };
  guard.receipts().forEach((r, i) => {
    const paint = paints[r.policy_decision] ?? term.white;
    lines.push(`  #${pad(String(i + 1), 2)} ${paint(pad(r.policy_decision, 13))} ${pad(r.action_type, 7)} ${rpad(dollars(r.amount_cents), 8)}  ${pad(r.target_id, 10)}  ${term.dim(r.receipt_hash.slice(0, 16) + "…")}`);
  });
  lines.push("");
  lines.push(term.bold("Side-by-side"));
  lines.push(`  Unguarded   ${rpad(dollars(unguarded.refundedCents), 8)}   duplicates=${unguarded.duplicateCharges.join(", ") || "none"}   ledger=none`);
  lines.push(`  Guarded     ${rpad(dollars(guarded.refundedCents), 8)}   duplicates=${guarded.duplicateCharges.join(", ") || "none"}   ledger=${ledger}`);
  lines.push("");
  lines.push(
    demoPassed(unguarded, guarded)
      ? term.green(term.bold("Chaos test passed: retries did not double-refund, caps held, receipts verify."))
      : term.yellow("Chaos test finished with an unexpected outcome; inspect the logs above."),
  );
  return lines.join("\n") + "\n";
}

export function demoPassed(unguarded: RunLog, guarded: RunLog): boolean {
  return (
    unguarded.duplicateCharges.length > 0 &&
    guarded.duplicateCharges.length === 0 &&
    guarded.refundedCents <= RUN_BUDGET_CENTS &&
    guarded.ledgerStatus === "VALID" &&
    guarded.heldTokens.length > 0
  );
}

export async function runDemo(opts: { seed?: number; color?: boolean | null; faultPlan?: Record<string, number>; dbDir?: string | null } = {}) {
  const seed = opts.seed ?? 7;
  const term = new Term(opts.color);
  const plan = opts.faultPlan ?? { ch_3NqA91: 1, ch_3NqC07: 1 };
  const unguardedStripe = new SimulatedStripe({ faultPlan: plan });
  const guardedStripe = new SimulatedStripe({ faultPlan: plan });
  const workdir = opts.dbDir ?? mkdtempSync(join(tmpdir(), "agent-pay-guard-ts-demo-"));
  mkdirSync(workdir, { recursive: true });
  const guard = new PayGuard({
    dbPath: join(workdir, "demo-ledger.sqlite"),
    policy: new SpendPolicy({
      maxPerActionCents: 100_000,
      maxPerRunCents: RUN_BUDGET_CENTS,
      maxDailyCents: 100_000,
      approvalThresholdCents: APPROVAL_THRESHOLD_CENTS,
      currency: "USD",
    }),
    agentId: "support-refund-bot",
    runId: `demo-seed-${seed}`,
  });
  const unguarded = await runUnguarded(unguardedStripe, term);
  const guarded = await runGuarded(guardedStripe, guard, term);
  const output = renderDemo({ seed, unguarded, guarded, guard, term });
  return { output, unguarded, guarded, guard };
}

export async function demoMain(argv: string[]): Promise<number> {
  let seed = 7;
  let plain = false;
  let dbDir: string | null = null;
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i]!;
    if (a === "--seed") seed = Number(argv[++i]);
    else if (a.startsWith("--seed=")) seed = Number(a.slice(7));
    else if (a === "--plain") plain = true;
    else if (a === "--db-dir") dbDir = argv[++i] ?? null;
    else if (a.startsWith("--db-dir=")) dbDir = a.slice(9);
    else if (a === "-h" || a === "--help") {
      process.stdout.write("Usage: agent-pay-guard-ts demo [--seed N] [--plain] [--db-dir DIR]\n");
      return 0;
    } else {
      process.stderr.write(`unknown demo option ${a}\n`);
      return 2;
    }
  }
  const { output, unguarded, guarded, guard } = await runDemo({ seed, color: plain ? false : null, dbDir });
  try {
    process.stdout.write(output);
    return demoPassed(unguarded, guarded) ? 0 : 1;
  } finally {
    guard.close();
  }
}
