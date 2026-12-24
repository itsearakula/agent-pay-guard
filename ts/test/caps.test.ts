import { expect, it } from "vitest";
import { PayGuard, SpendCapExceeded, SpendPolicy } from "../src/index.js";
import { makeGuard, rejects, tmp } from "./helpers.js";
import { join } from "node:path";

it("max per action blocks before execution", async () => {
  const guard = makeGuard();
  let n = 0;
  const err = await rejects<SpendCapExceeded>(guard.execute({ actionType: "payout", targetId: "acct_1", amountCents: 50_001, intentKey: "payout-1", fn: () => (n++, { ok: true }) }));
  expect(err).toBeInstanceOf(SpendCapExceeded);
  expect(err.capName).toBe("max_per_action_cents");
  expect(n).toBe(0);
  expect(guard.receipts().at(-1)!.policy_decision).toBe("BLOCKED");
});

it("max per run blocks cumulative spend", async () => {
  const guard = makeGuard();
  await guard.execute({ actionType: "refund", targetId: "ch_a", amountCents: 12_000, intentKey: "a", fn: () => ({ ok: 1 }) });
  const err = await rejects<SpendCapExceeded>(guard.execute({ actionType: "refund", targetId: "ch_b", amountCents: 9_000, intentKey: "b", fn: () => ({ ok: 2 }) }));
  expect(err.capName).toBe("max_per_run_cents");
  expect(err.consumedCents).toBe(12_000);
});

it("max daily blocks across runs", async () => {
  const db = join(tmp(), "daily.sqlite");
  const policy = new SpendPolicy({ maxDailyCents: 10_000, maxPerRunCents: 10_000 });
  const first = new PayGuard({ dbPath: db, hmacSecret: "test-hmac-secret", policy, runId: "run-1" });
  const second = new PayGuard({ dbPath: db, hmacSecret: "test-hmac-secret", policy, runId: "run-2" });
  await first.execute({ actionType: "refund", targetId: "ch_1", amountCents: 7_000, intentKey: "d1", fn: () => ({ ok: true }) });
  const err = await rejects<SpendCapExceeded>(second.execute({ actionType: "refund", targetId: "ch_2", amountCents: 4_000, intentKey: "d2", fn: () => ({ ok: true }) }));
  expect(err.capName).toBe("max_daily_cents");
});

it("blocked action does not consume budget, and retrying it stays blocked", async () => {
  const guard = makeGuard();
  const big = { actionType: "payout", targetId: "acct_x", amountCents: 80_000, intentKey: "too-big", fn: () => ({ ok: true }) };
  await expect(guard.execute(big)).rejects.toBeInstanceOf(SpendCapExceeded);
  const again = await rejects<SpendCapExceeded>(guard.execute(big));
  expect(again.capName).toBe("previous_block");
  expect(await guard.execute({ actionType: "refund", targetId: "ch_ok", amountCents: 5_000, intentKey: "ok", fn: () => ({ ok: true }) })).toEqual({ ok: true });
});

it("amount must be integer cents", async () => {
  const guard = makeGuard();
  await expect(guard.execute({ actionType: "refund", targetId: "ch_1", amountCents: 10.5, intentKey: "x", fn: () => null })).rejects.toBeInstanceOf(TypeError);
});

it("policy rejects invalid values", () => {
  expect(() => new SpendPolicy({ maxPerRunCents: -1 })).toThrow(/non-negative/);
  expect(() => new SpendPolicy({ currency: "US" })).toThrow(/ISO 4217/);
});
