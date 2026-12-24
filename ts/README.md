# agent-pay-guard-ts

TypeScript port of [agent-pay-guard](https://github.com/itsearakula/agent-pay-guard): an idempotency ledger, spend caps, dual-control approval holds, and HMAC-signed, hash-chained receipts for AI agents that move money. Same semantics, same SQLite schema, and byte-compatible canonical hashing, so a ledger written by the Python package can be read, replayed, and verified by the TypeScript package and vice versa (covered by a test).

## Install

Not on npm yet (npm publish pending). Install from GitHub after building, or from a local clone:

```bash
git clone https://github.com/itsearakula/agent-pay-guard
cd agent-pay-guard/ts && npm install && npm run build && npm pack
npm install /path/to/agent-pay-guard-ts-0.1.0.tgz   # in your project
```

Requires Node 20+. Storage uses the built-in `node:sqlite` on Node 22.13+. On Node 20–22.12, also install `better-sqlite3` version 12 (`npm install better-sqlite3@12`; version 13 needs Node 22+); it is an optional peer dependency. No other runtime dependencies.

## Quickstart

```ts
import { PayGuard, SpendPolicy, ApprovalRequired, SpendCapExceeded } from "agent-pay-guard-ts";

const guard = new PayGuard({
  dbPath: ".agent-pay-guard/ledger.sqlite",
  policy: new SpendPolicy({ maxPerRunCents: 20_000, maxDailyCents: 100_000, approvalThresholdCents: 25_000 }),
  agentId: "support-refund-bot",
});

try {
  const refund = await guard.execute({
    actionType: "refund",
    targetId: "ch_123",
    amountCents: 4500,
    intentKey: "ticket-1042",          // your business intent; retries must reuse it
    toolName: "stripe.refund",
    inputs: { chargeId: "ch_123", amountCents: 4500 },
    fn: ({ idempotencyKey }) =>
      stripe.refunds.create({ charge: "ch_123", amount: 4500 }, { idempotencyKey }),
  });
} catch (err) {
  if (err instanceof ApprovalRequired) console.log("held, token:", err.approvalToken);
  else if (err instanceof SpendCapExceeded) console.log("blocked by", err.capName);
  else throw err;
}

console.log(guard.verifyLedger().status); // VALID
```

Chaos demo (unguarded double refunds vs guarded):

```bash
npx agent-pay-guard-ts demo --plain
```

## Behaviour (mirrors Python)

- **Idempotency key**: SHA-256 of canonical JSON of `(action_type, target_id, amount_cents, currency, intent_key)`.
- **Retries**: a retry of a COMPLETED action returns the cached first result without calling `fn` again (`duplicatePolicy: "raise"` throws `DuplicateActionBlocked` instead).
- **Timeout after success**: if `fn` throws an error whose name or code indicates a timeout, the action is marked `IN_DOUBT`; the retry re-executes with the **same** downstream `idempotencyKey`, so an idempotent API such as Stripe does not pay twice. Other errors mark it `FAILED`; retries re-run policy checks.
- **Concurrency**: claims are atomic (SQLite `BEGIN IMMEDIATE`). A concurrent duplicate waits up to `inflightWaitMs` (default 5000) for the in-flight execution and then replays its result, or throws `ActionInFlight`.
- **Caps**: `maxPerActionCents`, `maxPerRunCents`, `maxDailyCents`. In-flight, in-doubt, held, approved and completed actions reserve budget. Breaches throw `SpendCapExceeded` and record a `BLOCKED` receipt.
- **Approvals**: amounts above `approvalThresholdCents` are held (`ApprovalRequired` with `approvalToken`). `guard.approve(token, { approver })` releases it; the caller re-invokes the tool to execute. `guard.reject(token, { approver, reason })` makes later attempts throw `ApprovalRejected`.
- **Receipts**: every decision appends a SHA-256 hash-chained receipt signed with HMAC-SHA256. `verifyLedger()` returns `VALID`, `TAMPERED` or `EMPTY`. The secret comes from `hmacSecret`, `AGENT_PAY_GUARD_HMAC_SECRET`, or a `<db>.hmac` sidecar (mode 0600) that is created automatically.

## API

| Export | Notes |
| --- | --- |
| `new PayGuard({ dbPath, store, policy, hmacSecret, agentId, runId, duplicatePolicy, inflightWaitMs })` | `store: new MemoryStore()` for tests; `dbPath: ":memory:"` also works. |
| `guard.execute({ actionType, targetId, amountCents, intentKey, fn, currency?, toolName?, inputs?, runId?, agentId? })` | `fn` receives `{ idempotencyKey }`; may be async. Returns a Promise. |
| `guard.approve / reject / pending / receipts / verifyLedger / newRun / idempotencyKey / close` | |
| `payGuard(fn, { actionType, targetArg, amountArg, intentArg?, currencyArg?, toolName?, guard? })` | Wraps `fn(argsObject, { idempotencyKey })`. Without `intentArg`, the intent is derived from the tool name and arguments. |
| `configure(options)` / `getDefaultGuard()` | Process-wide default guard for `payGuard`. |
| `verifyLedger(dbPath, { hmacSecret })` | Standalone verification. |
| `SQLiteStore`, `MemoryStore` | Ledger stores. |
| Errors | `PayGuardError`, `DuplicateActionBlocked`, `SpendCapExceeded`, `ApprovalRequired`, `ApprovalRejected`, `ActionInFlight`, `LedgerIntegrityError`, `PayGuardConfigError`. |

Option and method names are camelCase; stored records and JSON output keep the Python snake_case field names.

Differences from Python: `execute` is always async; the decorator takes a single arguments object instead of named positional parameters (bundlers and minifiers do not preserve parameter names).

## Adapters

### Vercel AI SDK (`agent-pay-guard-ts/ai-sdk`)

```ts
import { tool } from "ai";
import { z } from "zod";
import { PayGuard } from "agent-pay-guard-ts";
import { guardedToolDefinition } from "agent-pay-guard-ts/ai-sdk";

const guard = new PayGuard({ policy: { maxPerRunCents: 20_000 } });

const refund = tool(guardedToolDefinition(guard, {
  description: "Refund a charge",
  inputSchema: z.object({ chargeId: z.string(), amountCents: z.number().int(), intentKey: z.string() }),
  execute: async ({ chargeId, amountCents }, { idempotencyKey }) =>
    stripe.refunds.create({ charge: chargeId, amount: amountCents }, { idempotencyKey }),
}, { actionType: "refund", targetField: "chargeId", amountField: "amountCents", intentField: "intentKey" }));
```

You can also wrap only `execute` with `guardedExecute(guard, execute, fields)`. Default field names are `targetId`, `amountCents`, `intentKey`, `currency`. With `onGuardError: "result"`, guard errors are returned to the model as `{ guard_error: { type, message, approval_token? } }` instead of failing the step.

### MCP TypeScript SDK (`agent-pay-guard-ts/mcp`)

```ts
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { z } from "zod";
import { PayGuard } from "agent-pay-guard-ts";
import { guardedMcpTool } from "agent-pay-guard-ts/mcp";

const guard = new PayGuard({});
const server = new McpServer({ name: "payments", version: "1.0.0" });

server.registerTool(
  "refund",
  { inputSchema: { target_id: z.string(), amount_cents: z.number().int(), intent_key: z.string() } },
  guardedMcpTool(guard, async ({ target_id, amount_cents }, { idempotencyKey }) => {
    const r = await stripe.refunds.create({ charge: target_id, amount: amount_cents }, { idempotencyKey });
    return { content: [{ type: "text", text: JSON.stringify(r) }] };
  }, { actionType: "refund", toolName: "refund" }),
);
```

Default MCP field names match the Python adapter: `target_id`, `amount_cents`, `intent_key`, `currency`. With `onGuardError: "result"`, guard errors come back as `{ isError: true, content: [...] }`.

## CLI

```
agent-pay-guard-ts demo [--seed N] [--plain] [--db-dir DIR]
agent-pay-guard-ts verify [--db PATH]
agent-pay-guard-ts pending [--db PATH]
agent-pay-guard-ts approve <token> --approver NAME [--db PATH]
agent-pay-guard-ts reject <token> --approver NAME [--reason R] [--db PATH]
agent-pay-guard-ts receipts [--db PATH]
```

## Development

```bash
npm install
npm run typecheck
npm test
npm run build
```

## License

MIT
