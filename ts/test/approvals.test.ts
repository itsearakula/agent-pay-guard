import { expect, it } from "vitest";
import { ApprovalRejected, ApprovalRequired, PayGuard, SpendCapExceeded, SpendPolicy } from "../src/index.js";
import { makeGuard, rejects, tmp } from "./helpers.js";
import { join } from "node:path";

it("action above threshold is held", async () => {
  const guard = makeGuard();
  let n = 0;
  const err = await rejects<ApprovalRequired>(guard.execute({ actionType: "refund", targetId: "ch_vip", amountCents: 50_000, intentKey: "vip-1", fn: () => (n++, { ok: true }) }));
  expect(err).toBeInstanceOf(ApprovalRequired);
  expect(n).toBe(0);
  expect(err.approvalToken.startsWith("appr_")).toBe(true);
  expect(err.targetId).toBe("ch_vip");
  const pending = guard.pending();
  expect(pending).toHaveLength(1);
  expect(pending[0]!.status).toBe("PENDING_APPROVAL");
  expect(guard.receipts().at(-1)!.policy_decision).toBe("HELD");
  // retry while pending raises again with the same token
  const again = await rejects<ApprovalRequired>(guard.execute({ actionType: "refund", targetId: "ch_vip", amountCents: 50_000, intentKey: "vip-1", fn: () => (n++, { ok: true }) }));
  expect(again.approvalToken).toBe(err.approvalToken);
  expect(n).toBe(0);
});

it("approve then execute still respects caps", async () => {
  const guard = makeGuard();
  let n = 0;
  const refund = () => (n++, { id: "re_vip" });
  const a = { actionType: "refund", targetId: "ch_vip", amountCents: 30_000, intentKey: "vip-2", fn: refund };
  const err = await rejects<ApprovalRequired>(guard.execute(a));
  guard.approve(err.approvalToken, { approver: "alice" });
  await expect(guard.execute(a)).rejects.toBeInstanceOf(SpendCapExceeded);
  expect(n).toBe(0);
});

it("approve and release under caps", async () => {
  const guard = new PayGuard({ dbPath: join(tmp(), "approve.sqlite"), hmacSecret: "test-hmac-secret", policy: new SpendPolicy({ maxPerActionCents: 100_000, maxPerRunCents: 100_000, approvalThresholdCents: 25_000 }), runId: "approve-run" });
  let n = 0;
  const refund = () => (n++, { id: "re_ok" });
  const a = { actionType: "refund", targetId: "ch_vip", amountCents: 40_000, intentKey: "vip-3", fn: refund };
  const err = await rejects<ApprovalRequired>(guard.execute(a));
  const record = guard.approve(err.approvalToken, { approver: "bob" });
  expect(record.status).toBe("APPROVED");
  expect(await guard.execute(a)).toEqual({ id: "re_ok" });
  expect(n).toBe(1);
  expect(guard.receipts().map((r) => r.policy_decision)).toEqual(["HELD", "APPROVED", "ALLOW"]);
  expect(guard.verifyLedger().status).toBe("VALID");
});

it("reject blocks later execution", async () => {
  const guard = makeGuard();
  const a = { actionType: "refund", targetId: "ch_vip", amountCents: 40_000, intentKey: "vip-4", fn: () => ({ id: "nope" }) };
  const err = await rejects<ApprovalRequired>(guard.execute(a));
  guard.reject(err.approvalToken, { approver: "carol", reason: "out of policy" });
  const rejected = await rejects<ApprovalRejected>(guard.execute(a));
  expect(rejected).toBeInstanceOf(ApprovalRejected);
  expect(rejected.reason).toBe("out of policy");
});

it("approval errors on bad tokens and missing approver", async () => {
  const guard = makeGuard();
  expect(() => guard.approve("appr_missing", { approver: "x" })).toThrow(/unknown approval token/);
  const err = await rejects<ApprovalRequired>(guard.execute({ actionType: "refund", targetId: "v", amountCents: 40_000, intentKey: "v", fn: () => 1 }));
  expect(() => guard.approve(err.approvalToken, { approver: "" })).toThrow(/approver/);
  guard.approve(err.approvalToken, { approver: "x" });
  expect(() => guard.approve(err.approvalToken, { approver: "x" })).toThrow(/not pending/);
});

it("pending hold reserves run budget", async () => {
  const guard = new PayGuard({ dbPath: join(tmp(), "reserve.sqlite"), hmacSecret: "test-hmac-secret", policy: new SpendPolicy({ maxPerRunCents: 50_000, approvalThresholdCents: 25_000 }), runId: "reserve-run" });
  await expect(guard.execute({ actionType: "refund", targetId: "ch_vip", amountCents: 40_000, intentKey: "hold", fn: () => ({ ok: true }) })).rejects.toBeInstanceOf(ApprovalRequired);
  await expect(guard.execute({ actionType: "refund", targetId: "ch_small", amountCents: 15_000, intentKey: "small", fn: () => ({ ok: true }) })).rejects.toBeInstanceOf(SpendCapExceeded);
});
