/** MCP TypeScript SDK adapter. @modelcontextprotocol/sdk is an optional peer dependency. */

import type { PayGuard } from "../client.js";
import { guardErrorResult, paymentFields, type AiToolFields } from "./ai-sdk.js";

type AnyRecord = Record<string, unknown>;

export interface McpToolFields extends AiToolFields {
  /**
   * "throw" (default) propagates guard errors. "result" returns an MCP error result
   * { isError: true, content: [{ type: "text", text: JSON }] } describing the block or hold.
   */
  onGuardError?: "throw" | "result";
}

/**
 * Wrap an MCP tool handler (arguments, extra) => result so every invocation is ledgered and capped.
 * The handler receives { ...extra, idempotencyKey } as its second argument.
 */
export function guardedMcpTool<A extends AnyRecord, R, E extends (args: any, extra: any) => any>(
  guard: PayGuard,
  handler: E,
  fields: McpToolFields,
): (args: A, extra?: Parameters<E>[1]) => Promise<Awaited<ReturnType<E>> | ReturnType<typeof guardErrorResult> | McpErrorResult> {
  const toolName = fields.toolName ?? "mcp_payment_tool";
  return async (args, extra) => {
    const a = (args ?? {}) as AnyRecord;
    const { targetId, amountCents, intentKey, currency } = paymentFields(guard, a, {
      ...fields,
      targetField: fields.targetField ?? "target_id",
      amountField: fields.amountField ?? "amount_cents",
      intentField: fields.intentField ?? "intent_key",
    });
    try {
      return await guard.execute({
        actionType: fields.actionType,
        targetId,
        amountCents,
        currency,
        intentKey,
        toolName,
        inputs: a,
        fn: ({ idempotencyKey }) => handler(args, { ...(extra ?? {}), idempotencyKey }),
      });
    } catch (exc) {
      if (fields.onGuardError === "result") return mcpErrorResult(exc);
      throw exc;
    }
  };
}

export interface McpErrorResult {
  isError: true;
  content: { type: "text"; text: string }[];
}

export function mcpErrorResult(exc: unknown): McpErrorResult {
  return { isError: true, content: [{ type: "text", text: JSON.stringify(guardErrorResult(exc)) }] };
}
