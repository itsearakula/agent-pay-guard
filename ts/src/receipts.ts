/** HMAC-SHA256 / SHA-256 hash-chained action receipts and integrity checking. */

import { randomBytes } from "node:crypto";
import { GENESIS_HASH, canonicalDumps, hmacSha256Hex, sha256Hex } from "./hashing.js";
import { LedgerVerification, receiptBody, type PolicyDecision, type Receipt } from "./models.js";
import type { LedgerStore } from "./store.js";

export function utcNowIso(): string {
  return new Date().toISOString().replace(/\.\d{3}Z$/, "Z");
}

export function utcToday(): string {
  return new Date().toISOString().slice(0, 10);
}

export function uuidHex(): string {
  return randomBytes(16).toString("hex");
}

export function signReceipt(receipt: Receipt, secret: string): Receipt {
  receipt.receipt_hash = sha256Hex(canonicalDumps(receiptBody(receipt)));
  receipt.hmac = hmacSha256Hex(secret, receipt.receipt_hash);
  return receipt;
}

export interface ReceiptInput {
  store: LedgerStore;
  secret: string;
  agentId: string;
  runId: string;
  toolName: string;
  actionType: string;
  targetId: string;
  amountCents: number;
  currency: string;
  inputsHash: string;
  policyDecision: PolicyDecision;
  idempotencyKey: string;
  intentKey: string;
  detail?: string;
}

export function buildReceipt(i: ReceiptInput): Receipt {
  const previous = i.store.lastReceiptHash();
  const receipt: Receipt = {
    receipt_id: `rcpt_${uuidHex()}`,
    timestamp: utcNowIso(),
    agent_id: i.agentId,
    run_id: i.runId,
    tool_name: i.toolName,
    action_type: i.actionType,
    target_id: i.targetId,
    amount_cents: i.amountCents,
    currency: i.currency,
    inputs_hash: i.inputsHash,
    policy_decision: i.policyDecision,
    idempotency_key: i.idempotencyKey,
    previous_receipt_hash: previous || GENESIS_HASH,
    intent_key: i.intentKey,
    detail: i.detail ?? "",
    receipt_hash: "",
    hmac: "",
  };
  return signReceipt(receipt, i.secret);
}

export function appendSignedReceipt(i: ReceiptInput): Receipt {
  const receipt = buildReceipt(i);
  i.store.appendReceipt(receipt);
  return receipt;
}

export function verifyReceiptChain(receipts: Receipt[], secret: string): LedgerVerification {
  if (!receipts.length) return new LedgerVerification("EMPTY", 0);
  const errors: string[] = [];
  let expectedPrevious = GENESIS_HASH;
  receipts.forEach((receipt, idx) => {
    const index = idx + 1;
    const expectedHash = sha256Hex(canonicalDumps(receiptBody(receipt)));
    const expectedHmac = hmacSha256Hex(secret, expectedHash);
    if (receipt.previous_receipt_hash !== expectedPrevious) {
      errors.push(
        `receipt #${index} (${receipt.receipt_id}): previous hash mismatch ` +
          `(expected ${expectedPrevious.slice(0, 12)}…, got ${String(receipt.previous_receipt_hash).slice(0, 12)}…)`,
      );
    }
    if (receipt.receipt_hash !== expectedHash) {
      errors.push(`receipt #${index} (${receipt.receipt_id}): SHA-256 payload hash mismatch`);
    }
    if (receipt.hmac !== expectedHmac) {
      errors.push(`receipt #${index} (${receipt.receipt_id}): HMAC-SHA256 signature mismatch`);
    }
    expectedPrevious = receipt.receipt_hash || expectedHash;
  });
  return new LedgerVerification(errors.length ? "TAMPERED" : "VALID", receipts.length, errors);
}

export function verifyStore(store: LedgerStore, secret: string): LedgerVerification {
  return verifyReceiptChain(store.listReceipts(), secret);
}
