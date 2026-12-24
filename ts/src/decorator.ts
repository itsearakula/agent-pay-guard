/** payGuard() wrapper for money-moving tool functions that take a single arguments object. */

import { getDefaultGuard, type PayGuard } from "./client.js";
import { canonicalDumps, sha256Hex } from "./hashing.js";

export interface PayGuardWrapperOptions {
  actionType: string;
  /** Argument key holding the target id (e.g. "chargeId"). */
  targetArg: string;
  /** Argument key holding the integer amount in cents. */
  amountArg: string;
  intentArg?: string | null;
  currencyArg?: string | null;
  toolName?: string | null;
  guard?: PayGuard | null;
}

export type ToolArgs = Record<string, unknown>;

/**
 * Wrap a money-moving function with idempotency, caps, approvals, and receipts.
 * The wrapped function receives its arguments object plus a context carrying the ledger key.
 */
export function payGuard<A extends ToolArgs, T>(
  fn: (args: A, ctx: { idempotencyKey: string }) => T | Promise<T>,
  options: PayGuardWrapperOptions,
): (args: A) => Promise<T> {
  const wrapped = async (args: A): Promise<T> => {
    const active = options.guard ?? getDefaultGuard();
    const a = (args ?? {}) as ToolArgs;
    const targetId = String(a[options.targetArg]);
    const amountCents = a[options.amountArg] as number;
    const currency = options.currencyArg ? String(a[options.currencyArg]) : null;
    const tool = options.toolName || fn.name || "tool";
    const inputs: ToolArgs = {};
    for (const [k, v] of Object.entries(a)) if (k !== "idempotencyKey" && k !== "idempotency_key") inputs[k] = v;
    let intentKey: string;
    if (options.intentArg && a[options.intentArg] !== undefined && a[options.intentArg] !== null) {
      intentKey = String(a[options.intentArg]);
    } else {
      intentKey = sha256Hex(canonicalDumps({ tool, arguments: inputs }));
    }
    return active.execute<T>({
      actionType: options.actionType,
      targetId,
      amountCents,
      currency,
      intentKey,
      toolName: tool,
      inputs,
      fn: ({ idempotencyKey }) => fn(args, { idempotencyKey }),
    });
  };
  Object.defineProperty(wrapped, "name", { value: options.toolName || fn.name || "guarded" });
  return wrapped;
}
