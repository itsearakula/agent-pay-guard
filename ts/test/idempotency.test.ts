import { describe, expect, it } from "vitest";
import { DuplicateActionBlocked, PayGuard, SpendPolicy, idempotencyKey } from "../src/index.js";
import { makeGuard, rejects, tmp } from "./helpers.js";
import { join } from "node:path";

describe("idempotency", () => {
  it("key is deterministic", () => {
    const k = { actionType: "refund", targetId: "ch_1", amountCents: 4500, currency: "USD", intentKey: "ticket-1" };
    expect(idempotencyKey(k)).toBe(idempotencyKey(k));
    expect(idempotencyKey(k)).not.toBe(idempotencyKey({ ...k, amountCents: 4501 }));
    expect(idempotencyKey(k)).toMatch(/^[0-9a-f]{64}$/);
  });

  it("retry returns cached result without second call", async () => {
    const guard = makeGuard();
    let n = 0;
    const refund = () => (n++, { id: "re_1", status: "succeeded" });
    const args = { actionType: "refund", targetId: "ch_1", amountCents: 4500, intentKey: "ticket-1", fn: refund, toolName: "stripe.refund", inputs: { charge_id: "ch_1", amount_cents: 4500 } };
    const first = await guard.execute(args);
    const second = await guard.execute(args);
    expect(first).toEqual({ id: "re_1", status: "succeeded" });
    expect(second).toEqual(first);
    expect(n).toBe(1);
    expect(guard.receipts().map((r) => r.policy_decision)).toEqual(["ALLOW", "DEDUPLICATED"]);
  });

  it("duplicate policy raise", async () => {
    const guard = new PayGuard({ dbPath: join(tmp(), "raise.sqlite"), hmacSecret: "test-hmac-secret", policy: new SpendPolicy({ maxPerRunCents: 20_000 }), duplicatePolicy: "raise", runId: "run-raise" });
    await guard.execute({ actionType: "refund", targetId: "ch_9", amountCents: 1000, intentKey: "t", fn: () => ({ ok: true }) });
    const err = await rejects<DuplicateActionBlocked>(guard.execute({ actionType: "refund", targetId: "ch_9", amountCents: 1000, intentKey: "t", fn: () => ({ ok: false }) }));
    expect(err).toBeInstanceOf(DuplicateActionBlocked);
    expect(err.cachedResult).toEqual({ ok: true });
  });

  it("timeout then retry uses same downstream key", async () => {
    const guard = makeGuard();
    const seen: string[] = [];
    let processed = false;
    const flaky = async ({ idempotencyKey }: { idempotencyKey: string }) => {
      seen.push(idempotencyKey);
      if (!processed) {
        processed = true;
        throw Object.assign(new Error("stripe timeout after processing"), { name: "TimeoutError" });
      }
      return { id: "re_timeout", status: "succeeded" };
    };
    const a = { actionType: "refund", targetId: "ch_timeout", amountCents: 2000, intentKey: "ticket-timeout", fn: flaky };
    await expect(guard.execute(a)).rejects.toThrow(/timeout/);
    const key = guard.idempotencyKey({ actionType: "refund", targetId: "ch_timeout", amountCents: 2000, intentKey: "ticket-timeout" });
    expect(guard.store.getAction(key)?.status).toBe("IN_DOUBT");
    const result = await guard.execute(a);
    expect(result.id).toBe("re_timeout");
    expect(seen).toHaveLength(2);
    expect(seen[0]).toBe(seen[1]);
    expect(seen[0]).toBe(key);
  });

  it("non-timeout failure is FAILED and retried", async () => {
    const guard = makeGuard();
    let n = 0;
    const fn = () => {
      if (++n === 1) throw new Error("card declined");
      return { ok: true };
    };
    const a = { actionType: "refund", targetId: "ch_f", amountCents: 1000, intentKey: "f", fn };
    await expect(guard.execute(a)).rejects.toThrow("card declined");
    expect(await guard.execute(a)).toEqual({ ok: true });
    expect(n).toBe(2);
    expect(guard.receipts().map((r) => r.policy_decision)).toEqual(["FAILED", "ALLOW"]);
  });

  it("concurrent retries execute once", async () => {
    const guard = makeGuard();
    let n = 0;
    const refund = async () => {
      n++;
      await new Promise((r) => setTimeout(r, 50));
      return { n };
    };
    const results = await Promise.all(
      Array.from({ length: 8 }, () => guard.execute({ actionType: "charge", targetId: "cus_1", amountCents: 1500, intentKey: "order-77", fn: refund })),
    );
    expect(n).toBe(1);
    for (const r of results) expect(r).toEqual({ n: 1 });
  });

  it("concurrent retries across two guards on one SQLite file execute once", async () => {
    const db = join(tmp(), "shared.sqlite");
    const a = new PayGuard({ dbPath: db, hmacSecret: "s", inflightWaitMs: 3000 });
    const b = new PayGuard({ dbPath: db, hmacSecret: "s", inflightWaitMs: 3000 });
    let n = 0;
    const fn = async () => {
      n++;
      await new Promise((r) => setTimeout(r, 60));
      return { n };
    };
    const call = (g: PayGuard) => g.execute({ actionType: "charge", targetId: "c", amountCents: 100, intentKey: "x", fn });
    const res = await Promise.all([call(a), call(b), call(a)]);
    expect(n).toBe(1);
    expect(res).toEqual([{ n: 1 }, { n: 1 }, { n: 1 }]);
  });

  it("different intent keys are independent", async () => {
    const guard = makeGuard();
    let n = 0;
    const refund = () => ({ n: ++n });
    await guard.execute({ actionType: "refund", targetId: "ch_1", amountCents: 1000, intentKey: "a", fn: refund });
    await guard.execute({ actionType: "refund", targetId: "ch_1", amountCents: 1000, intentKey: "b", fn: refund });
    expect(n).toBe(2);
  });

  it("works with the in-memory store", async () => {
    const { MemoryStore } = await import("../src/index.js");
    const guard = new PayGuard({ store: new MemoryStore(), policy: policy0() });
    let n = 0;
    const fn = () => ({ n: ++n });
    await guard.execute({ actionType: "refund", targetId: "m", amountCents: 100, intentKey: "m", fn });
    expect(await guard.execute({ actionType: "refund", targetId: "m", amountCents: 100, intentKey: "m", fn })).toEqual({ n: 1 });
    expect(guard.verifyLedger().status).toBe("VALID");
  });
});

function policy0() {
  return new SpendPolicy({});
}
