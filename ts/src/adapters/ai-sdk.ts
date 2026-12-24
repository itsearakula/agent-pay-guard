/** Vercel AI SDK adapter. The `ai` package is an optional peer dependency. */

import type { PayGuard } from "../client.js";
import { PayGuardError } from "../exceptions.js";

export interface AiToolFields {
  actionType: string;
  targetField?: string;
  amountField?: string;
  intentField?: string;
  currencyField?: string;
  toolName?: string;
  /**
   * "throw" (default) propagates guard errors. "result" returns
   * { guard_error: { type, message, approval_token? } } so the model can react
   * (e.g. tell the user the payment is waiting for approval) instead of the step failing.
   */
  onGuardError?: "throw" | "result";
}

export interface GuardErrorResult {
  guard_error: { type: string; message: string; approval_token?: string; idempotency_key?: string };
}

type AnyRecord = Record<string, unknown>;

export function guardErrorResult(exc: unknown): GuardErrorResult {
  const e = exc as { name?: string; message?: string; approvalToken?: string; idempotencyKey?: string };
  const out: GuardErrorResult = { guard_error: { type: e?.name ?? "Error", message: e?.message ?? String(exc) } };
  if (e?.approvalToken) out.guard_error.approval_token = e.approvalToken;
  if (e?.idempotencyKey) out.guard_error.idempotency_key = e.idempotencyKey;
  return out;
}

export function isGuardError(exc: unknown): boolean {
  return exc instanceof PayGuardError;
}

export function paymentFields(guard: PayGuard, args: AnyRecord, f: AiToolFields) {
  const targetId = String(args[f.targetField ?? "targetId"]);
  const amountCents = Number(args[f.amountField ?? "amountCents"]);
  const rawIntent = args[f.intentField ?? "intentKey"];
  const intentKey =
    rawIntent !== undefined && rawIntent !== null && rawIntent !== ""
      ? String(rawIntent)
      : `${f.actionType}:${targetId}:${amountCents}`;
  const rawCurrency = args[f.currencyField ?? "currency"];
  const currency = rawCurrency ? String(rawCurrency) : guard.policy.currency;
  return { targetId, amountCents, intentKey, currency };
}

/**
 * Wrap a Vercel AI SDK tool `execute` function so every call goes through the ledger.
 * The wrapped execute receives the AI SDK call options merged with { idempotencyKey },
 * which it can forward to Stripe (or any idempotent API).
 *
 *   execute: guardedExecute(guard, async ({ chargeId, amountCents }, { idempotencyKey }) => ..., { actionType: "refund" })
 */
export function guardedExecute<I extends AnyRecord, E extends (input: any, options: any) => any>(
  guard: PayGuard,
  execute: E,
  fields: AiToolFields,
): (input: I, options: Parameters<E>[1]) => Promise<Awaited<ReturnType<E>> | GuardErrorResult> {
  const toolName = fields.toolName ?? (execute.name && execute.name !== "execute" ? execute.name : "ai_tool");
  return async (input, options) => {
    const args = (input ?? {}) as AnyRecord;
    const { targetId, amountCents, intentKey, currency } = paymentFields(guard, args, fields);
    try {
      return await guard.execute({
        actionType: fields.actionType,
        targetId,
        amountCents,
        currency,
        intentKey,
        toolName,
        inputs: args,
        fn: ({ idempotencyKey }) => execute(input, { ...(options ?? {}), idempotencyKey }),
      });
    } catch (exc) {
      if (fields.onGuardError === "result" && isGuardError(exc)) return guardErrorResult(exc);
      throw exc;
    }
  };
}

/**
 * Return a copy of a Vercel AI SDK tool definition ({ description, inputSchema, execute }) whose
 * execute runs through the guard. Pass it to `tool()` from "ai":
 *
 *   const refund = tool(guardedToolDefinition(guard, { description, inputSchema, execute }, { actionType: "refund" }));
 */
export function guardedToolDefinition<D extends { execute?: (...args: any[]) => any }>(
  guard: PayGuard,
  definition: D,
  fields: AiToolFields,
): D {
  if (!definition.execute) throw new TypeError("tool definition has no execute function");
  return { ...definition, execute: guardedExecute(guard, definition.execute as any, fields) } as D;
}
