import { expect, it } from "vitest";
import { execFileSync } from "node:child_process";
import { join } from "node:path";
import { ApprovalRequired, PayGuard, SpendPolicy } from "../src/index.js";
import { RUN_BUDGET_CENTS, runDemo } from "../src/demo.js";
import { main } from "../src/cli.js";
import { rejects, tmp } from "./helpers.js";

it("chaos demo: guarded beats unguarded", async () => {
  const { output, unguarded, guarded, guard } = await runDemo({ seed: 7, color: false, dbDir: tmp() });
  expect(unguarded.duplicateCharges.length).toBeGreaterThan(0);
  expect(unguarded.refundedCents).toBeGreaterThan(RUN_BUDGET_CENTS);
  expect(guarded.duplicateCharges).toEqual([]);
  expect(guarded.refundedCents).toBeLessThanOrEqual(RUN_BUDGET_CENTS);
  expect(guarded.heldTokens.length).toBeGreaterThan(0);
  expect(guarded.ledgerStatus).toBe("VALID");
  for (const s of ["RUN A", "RUN B", "verifyLedger() -> VALID", "PENDING_APPROVAL", "DOUBLE REFUND"]) expect(output).toContain(s);
  expect(guard.verifyLedger().ok).toBe(true);
  guard.close();
});

it("demo and cli entrypoints", () => {
  const cli = join(process.cwd(), "dist", "cli.js");
  execFileSync("npx", ["tsc", "-p", "tsconfig.build.json"]);
  const out = execFileSync("node", [cli, "demo", "--plain", "--seed", "7", "--db-dir", tmp()]).toString();
  expect(out).toContain("Unguarded");
  expect(out).toContain("Guarded");
  expect(out).toContain("VALID");
  expect(execFileSync("node", [join(process.cwd(), "dist", "cli.js"), "--help"]).toString()).toContain("agent-pay-guard-ts");
}, 60_000);

it("cli pending/approve/verify/receipts", async () => {
  const db = join(tmp(), "cli.sqlite");
  process.env.AGENT_PAY_GUARD_HMAC_SECRET = "test-hmac-secret";
  const guard = new PayGuard({ dbPath: db, hmacSecret: "test-hmac-secret", policy: new SpendPolicy({ approvalThresholdCents: 1000, maxPerRunCents: 50_000 }), runId: "cli-run" });
  const err = await rejects<ApprovalRequired>(guard.execute({ actionType: "refund", targetId: "ch_cli", amountCents: 2500, intentKey: "cli-1", fn: () => ({ ok: true }) }));
  guard.close();
  const token = err.approvalToken;
  const chunks: string[] = [];
  const orig = process.stdout.write.bind(process.stdout);
  (process.stdout as { write: unknown }).write = (s: string) => (chunks.push(String(s)), true);
  try {
    expect(await main(["pending", "--db", db])).toBe(0);
    expect(JSON.parse(chunks.splice(0).join(""))[0].approval_token).toBe(token);
    expect(await main(["approve", token, "--db", db, "--approver", "dana"])).toBe(0);
    expect(JSON.parse(chunks.splice(0).join("")).status).toBe("APPROVED");
    expect(await main(["verify", "--db", db])).toBe(0);
    expect(JSON.parse(chunks.splice(0).join("")).status).toBe("VALID");
    expect(await main(["receipts", "--db", db])).toBe(0);
    expect(JSON.parse(chunks.splice(0).join(""))[0].policy_decision).toBe("HELD");
  } finally {
    (process.stdout as { write: unknown }).write = orig;
  }
});
