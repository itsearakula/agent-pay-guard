import { expect, it } from "vitest";
import { execFileSync } from "node:child_process";
import { existsSync, statSync } from "node:fs";
import { join } from "node:path";
import { MemoryStore, PayGuard, SQLiteStore, verifyLedger } from "../src/index.js";
import { makeGuard, tmp } from "./helpers.js";

const allow = (g: PayGuard, target: string, amount: number, intent: string) =>
  g.execute({ actionType: "refund", targetId: target, amountCents: amount, intentKey: intent, fn: () => ({ id: "re_" + target }), inputs: { target, amount } });

it("verify ledger valid chain", async () => {
  const guard = makeGuard();
  await allow(guard, "ch_1", 1000, "a");
  await allow(guard, "ch_2", 2000, "b");
  const result = guard.verifyLedger();
  expect(result.status).toBe("VALID");
  expect(result.receiptCount).toBe(2);
  expect(result.ok).toBe(true);
  const receipts = guard.receipts();
  expect(receipts[0]!.previous_receipt_hash).toBe("0".repeat(64));
  expect(receipts[1]!.previous_receipt_hash).toBe(receipts[0]!.receipt_hash);
  expect(receipts[0]!.hmac).toBeTruthy();
  expect(receipts[0]!.inputs_hash).toBeTruthy();
  expect(receipts[0]!.agent_id).toBe("test-agent");
  expect(receipts[0]!.run_id).toBe("test-run");
});

for (const Store of [SQLiteStore, MemoryStore] as const) {
  const mk = () => {
    const store = Store === SQLiteStore ? new SQLiteStore(join(tmp(), "t.sqlite")) : new MemoryStore();
    return { store, guard: new PayGuard({ store, hmacSecret: "test-hmac-secret" }) };
  };
  it(`${Store.name}: tamper amount is detected`, async () => {
    const { store, guard } = mk();
    await allow(guard, "ch_1", 1000, "a");
    const r = { ...guard.receipts()[0]!, amount_cents: 999_999 };
    store.tamperReceiptPayload(1, r);
    const res = guard.verifyLedger();
    expect(res.status).toBe("TAMPERED");
    expect(res.errors.length).toBeGreaterThan(0);
    expect(res.ok).toBe(false);
  });
  it(`${Store.name}: tamper hmac is detected`, async () => {
    const { store, guard } = mk();
    await allow(guard, "ch_1", 1000, "a");
    store.tamperReceiptPayload(1, { ...guard.receipts()[0]!, hmac: "0".repeat(64) });
    expect(guard.verifyLedger().status).toBe("TAMPERED");
  });
  it(`${Store.name}: broken chain link is detected`, async () => {
    const { store, guard } = mk();
    await allow(guard, "ch_1", 1000, "a");
    await allow(guard, "ch_2", 2000, "b");
    store.tamperReceiptPayload(2, { ...guard.receipts()[1]!, previous_receipt_hash: "f".repeat(64) });
    const res = guard.verifyLedger();
    expect(res.status).toBe("TAMPERED");
    expect(res.errors.some((e) => e.includes("previous hash mismatch"))).toBe(true);
  });
}

it("wrong secret is detected", async () => {
  const store = new MemoryStore();
  const guard = new PayGuard({ store, hmacSecret: "one" });
  await allow(guard, "ch_1", 1000, "a");
  expect(verifyLedger(null, { store, hmacSecret: "two" }).status).toBe("TAMPERED");
});

it("empty ledger is empty", () => {
  const result = makeGuard().verifyLedger();
  expect(result.status).toBe("EMPTY");
  expect(result.ok).toBe(true);
});

it("sidecar secret persists and standalone verify works", async () => {
  const db = join(tmp(), "side.sqlite");
  const g = new PayGuard({ dbPath: db });
  await allow(g, "ch_1", 1000, "a");
  g.close();
  expect(existsSync(db + ".hmac")).toBe(true);
  expect(statSync(db + ".hmac").mode & 0o777).toBe(0o600);
  expect(verifyLedger(db).status).toBe("VALID");
});

it("TypeScript and Python ledgers verify each other", async () => {
  const dir = tmp();
  const db = join(dir, "cross.sqlite");
  const py = join(process.cwd(), "..", "src");
  const script = `
import sys; sys.path.insert(0, ${JSON.stringify(py)})
from agent_pay_guard import PayGuard, verify_ledger
g = PayGuard(db_path=${JSON.stringify(db)}, hmac_secret="cross-secret", run_id="py")
g.execute(action_type="refund", target_id="ch_py", amount_cents=1200, intent_key="p", fn=lambda: {"id": "re_py"})
k = g.idempotency_key(action_type="refund", target_id="ch_ts", amount_cents=700, currency="USD", intent_key="t")
row = g.store.get_action(k)
print(verify_ledger(${JSON.stringify(db)}, hmac_secret="cross-secret").status, "TSROW" if row and row.status == "COMPLETED" else "NOTS", row.result_json if row else "")
`;
  const g = new PayGuard({ dbPath: db, hmacSecret: "cross-secret", runId: "ts" });
  execFileSync("python3", ["-c", script.replace(/print\(.*\)$/m, "pass")]);
  // Python wrote ch_py; now TS replays it (same key) and writes its own action.
  let calls = 0;
  const replay = await g.execute({ actionType: "refund", targetId: "ch_py", amountCents: 1200, intentKey: "p", fn: () => (calls++, {}) });
  expect(replay).toEqual({ id: "re_py" });
  expect(calls).toBe(0);
  await g.execute({ actionType: "refund", targetId: "ch_ts", amountCents: 700, intentKey: "t", fn: () => ({ id: "re_ts" }) });
  expect(g.verifyLedger().status).toBe("VALID");
  g.close();
  const out = execFileSync("python3", ["-c", script]).toString();
  expect(out).toContain("VALID TSROW");
  expect(out).toContain("re_ts");
});
