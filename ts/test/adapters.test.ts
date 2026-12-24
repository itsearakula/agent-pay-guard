import { expect, it } from "vitest";
import { tool } from "ai";
import { z } from "zod";
import { ApprovalRequired, payGuard } from "../src/index.js";
import { guardedExecute, guardedToolDefinition } from "../src/adapters/ai-sdk.js";
import { guardedMcpTool } from "../src/adapters/mcp.js";
import { makeGuard, rejects } from "./helpers.js";

it("payGuard wrapper injects idempotency key", async () => {
  const guard = makeGuard();
  const seen: string[] = [];
  const refundCharge = payGuard(
    async (a: { chargeId: string; amountCents: number; intentKey: string }, ctx) => {
      seen.push(ctx.idempotencyKey);
      return { chargeId: a.chargeId, key: ctx.idempotencyKey };
    },
    { actionType: "refund", targetArg: "chargeId", amountArg: "amountCents", intentArg: "intentKey", guard },
  );
  const first = await refundCharge({ chargeId: "ch_1", amountCents: 1200, intentKey: "ticket" });
  const second = await refundCharge({ chargeId: "ch_1", amountCents: 1200, intentKey: "ticket" });
  expect(first).toEqual(second);
  expect(seen).toHaveLength(1);
  expect(seen[0]).toBeTruthy();
});

it("payGuard derives intent from arguments when no intent arg", async () => {
  const guard = makeGuard();
  let n = 0;
  const f = payGuard(async (_a: { chargeId: string; amountCents: number }) => ({ n: ++n }), { actionType: "refund", targetArg: "chargeId", amountArg: "amountCents", guard });
  await f({ chargeId: "d", amountCents: 100 });
  await f({ chargeId: "d", amountCents: 100 });
  expect(n).toBe(1);
});

it("Vercel AI SDK tool replays duplicates and forwards the key", async () => {
  const guard = makeGuard();
  let n = 0;
  const keys: string[] = [];
  const refund = tool(
    guardedToolDefinition(
      guard,
      {
        description: "Refund a charge",
        inputSchema: z.object({ chargeId: z.string(), amountCents: z.number(), intentKey: z.string() }),
        execute: async ({ chargeId }: { chargeId: string; amountCents: number; intentKey: string }, opts: any) => {
          n++;
          keys.push(opts.idempotencyKey);
          return { chargeId, n };
        },
      },
      { actionType: "refund" },
    ),
  );
  const exec = refund.execute!;
  const input = { chargeId: "ch_ai", amountCents: 1500, intentKey: "ai-1" };
  const opts = { toolCallId: "c1", messages: [] } as never;
  const first = await exec(input, opts);
  const second = await exec(input, opts);
  expect(first).toEqual({ chargeId: "ch_ai", n: 1 });
  expect(second).toEqual(first);
  expect(n).toBe(1);
  expect(keys[0]).toMatch(/^[0-9a-f]{64}$/);
});

it("guardedExecute can surface holds as a result", async () => {
  const guard = makeGuard();
  const exec = guardedExecute(guard, async () => ({ ok: true }), { actionType: "refund", onGuardError: "result" });
  const out = await exec({ chargeId: "vip", amountCents: 40_000, intentKey: "v" }, undefined);
  expect((out as { guard_error: { type: string; approval_token: string } }).guard_error.type).toBe("ApprovalRequired");
  const strict = guardedExecute(guard, async () => ({ ok: true }), { actionType: "refund" });
  await expect(strict({ chargeId: "vip", amountCents: 40_000, intentKey: "v" }, undefined)).rejects.toBeInstanceOf(ApprovalRequired);
});

it("MCP adapter replays and forwards the key", async () => {
  const guard = makeGuard();
  let n = 0;
  const handler = guardedMcpTool(
    guard,
    async (args: { target_id: string; amount_cents: number; intent_key: string }, extra: { idempotencyKey: string }) => {
      n++;
      return { content: [{ type: "text", text: JSON.stringify({ ok: true, key: extra.idempotencyKey, n }) }] };
    },
    { actionType: "refund" },
  );
  const args = { target_id: "ch_mcp", amount_cents: 1800, intent_key: "mcp-1" };
  const first = await handler(args);
  const second = await handler(args);
  expect(first).toEqual(second);
  expect(n).toBe(1);
  expect(JSON.parse((first as { content: { text: string }[] }).content[0]!.text).key).toMatch(/^[0-9a-f]{64}$/);
});

it("MCP adapter returns isError result for guard errors when asked", async () => {
  const guard = makeGuard();
  const handler = guardedMcpTool(guard, async () => ({ content: [] }), { actionType: "refund", onGuardError: "result" });
  const out = (await handler({ target_id: "big", amount_cents: 90_000, intent_key: "b" })) as { isError: boolean; content: { text: string }[] };
  expect(out.isError).toBe(true);
  expect(JSON.parse(out.content[0]!.text).guard_error.type).toBe("SpendCapExceeded");
});

it("MCP adapter works end-to-end through the MCP SDK server", async () => {
  const { McpServer } = await import("@modelcontextprotocol/sdk/server/mcp.js");
  const { Client } = await import("@modelcontextprotocol/sdk/client/index.js");
  const { InMemoryTransport } = await import("@modelcontextprotocol/sdk/inMemory.js");
  const guard = makeGuard();
  let n = 0;
  const server = new McpServer({ name: "payments", version: "0.0.1" });
  server.registerTool(
    "refund",
    { description: "refund", inputSchema: { target_id: z.string(), amount_cents: z.number(), intent_key: z.string() } },
    guardedMcpTool(
      guard,
      async (_args: { target_id: string; amount_cents: number; intent_key: string }) => ({ content: [{ type: "text" as const, text: String(++n) }] }),
      { actionType: "refund", toolName: "refund" },
    ) as never,
  );
  const [ct, st] = InMemoryTransport.createLinkedPair();
  await server.connect(st);
  const client = new Client({ name: "c", version: "0" });
  await client.connect(ct);
  const call = () => client.callTool({ name: "refund", arguments: { target_id: "ch_e2e", amount_cents: 900, intent_key: "e" } });
  const a = (await call()) as { content: { text: string }[] };
  const b = (await call()) as { content: { text: string }[] };
  expect(a.content[0]!.text).toBe("1");
  expect(b.content[0]!.text).toBe("1");
  expect(n).toBe(1);
  await client.close();
});

void rejects;
