import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { PayGuard, SpendPolicy } from "../src/index.js";

export function tmp(): string {
  return mkdtempSync(join(tmpdir(), "apg-ts-"));
}

export const policy = () =>
  new SpendPolicy({
    maxPerActionCents: 50_000,
    maxPerRunCents: 20_000,
    maxDailyCents: 40_000,
    approvalThresholdCents: 25_000,
    currency: "USD",
  });

export function makeGuard(extra: ConstructorParameters<typeof PayGuard>[0] = {}): PayGuard {
  return new PayGuard({
    dbPath: join(tmp(), "ledger.sqlite"),
    hmacSecret: "test-hmac-secret",
    policy: policy(),
    agentId: "test-agent",
    runId: "test-run",
    inflightWaitMs: 2000,
    ...extra,
  });
}

export async function rejects<E = any>(p: Promise<unknown>): Promise<E> {
  try {
    await p;
  } catch (e) {
    return e as E;
  }
  throw new Error("expected promise to reject");
}
