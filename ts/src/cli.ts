#!/usr/bin/env node
/** Command-line interface for agent-pay-guard-ts. */

import { realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { PayGuard, verifyLedger } from "./client.js";
import { demoMain } from "./demo.js";
import { DEFAULT_DB_PATH } from "./store.js";

const USAGE = `agent-pay-guard-ts — idempotency, spend caps, dual-control approvals, and signed receipts for agent payments.

Usage: agent-pay-guard-ts <command> [options]

Commands:
  demo [--seed N] [--plain] [--db-dir DIR]     Run the unguarded vs guarded chaos test
  verify [--db PATH]                           Verify the signed receipt chain
  pending [--db PATH]                          List actions waiting for dual-control approval
  approve <token> --approver NAME [--db PATH]  Approve a held action
  reject <token> --approver NAME [--reason R] [--db PATH]
  receipts [--db PATH]                         Print the signed receipt chain as JSON
`;

function opt(args: string[], name: string): string | undefined {
  const i = args.indexOf(name);
  if (i >= 0) return args[i + 1];
  const eq = args.find((a) => a.startsWith(name + "="));
  return eq ? eq.slice(name.length + 1) : undefined;
}

function positional(args: string[]): string[] {
  const out: string[] = [];
  for (let i = 0; i < args.length; i++) {
    const a = args[i]!;
    if (a === "--db" || a === "--approver" || a === "--reason") {
      i++;
      continue;
    }
    if (a.startsWith("--")) continue;
    out.push(a);
  }
  return out;
}

export async function main(argv: string[] = process.argv.slice(2)): Promise<number> {
  const [command, ...rest] = argv;
  if (!command || command === "-h" || command === "--help") {
    process.stdout.write(USAGE);
    return command ? 0 : 2;
  }
  if (command === "demo") return demoMain(rest);
  const db = opt(rest, "--db") ?? DEFAULT_DB_PATH;

  if (command === "verify") {
    const result = verifyLedger(db);
    process.stdout.write(JSON.stringify(result.toJSON(), null, 2) + "\n");
    return result.ok ? 0 : 2;
  }

  const guard = new PayGuard({ dbPath: db });
  try {
    if (command === "pending") {
      const rows = guard.pending().map((r) => ({
        approval_token: r.approval_token,
        action_type: r.action_type,
        target_id: r.target_id,
        amount_cents: r.amount_cents,
        currency: r.currency,
        run_id: r.run_id,
        status: r.status,
      }));
      process.stdout.write(JSON.stringify(rows, null, 2) + "\n");
      return 0;
    }
    if (command === "approve" || command === "reject") {
      const token = positional(rest)[0];
      const approver = opt(rest, "--approver");
      if (!token || !approver) {
        process.stderr.write(`usage: agent-pay-guard-ts ${command} <token> --approver NAME [--db PATH]\n`);
        return 2;
      }
      const record =
        command === "approve"
          ? guard.approve(token, { approver })
          : guard.reject(token, { approver, reason: opt(rest, "--reason") ?? "" });
      const out: Record<string, unknown> = {
        status: record.status,
        approval_token: record.approval_token,
        approver: record.approver,
        idempotency_key: record.idempotency_key,
      };
      if (command === "reject") out.reason = record.reject_reason;
      process.stdout.write(JSON.stringify(out, null, 2) + "\n");
      return 0;
    }
    if (command === "receipts") {
      process.stdout.write(JSON.stringify(guard.receipts(), null, 2) + "\n");
      return 0;
    }
  } finally {
    guard.close();
  }
  process.stderr.write(`unknown command ${command}\n\n${USAGE}`);
  return 2;
}

const invoked = (() => {
  try {
    return !!process.argv[1] && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url);
  } catch {
    return false;
  }
})();
if (invoked) main().then(
  (code) => {
    process.exitCode = code;
  },
  (err) => {
    process.stderr.write(`${err instanceof Error ? err.name + ": " + err.message : String(err)}\n`);
    process.exitCode = 1;
  },
);
