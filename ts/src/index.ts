/** agent-pay-guard-ts: stop AI agents from silently moving money twice. */

export {
  PayGuard,
  configure,
  getDefaultGuard,
  verifyLedger,
  type PayGuardOptions,
  type ExecuteOptions,
  type GuardContext,
  type GuardedFn,
  type DuplicatePolicy,
} from "./client.js";
export { payGuard, type PayGuardWrapperOptions } from "./decorator.js";
export {
  ActionInFlight,
  ApprovalRejected,
  ApprovalRequired,
  DuplicateActionBlocked,
  LedgerIntegrityError,
  PayGuardConfigError,
  PayGuardError,
  SpendCapExceeded,
} from "./exceptions.js";
export {
  LedgerVerification,
  SpendPolicy,
  ValueError,
  type ActionRecord,
  type ActionStatus,
  type PolicyDecision,
  type Receipt,
  type SpendPolicyInit,
} from "./models.js";
export { MemoryStore, SQLiteStore, openStore, type LedgerStore } from "./store.js";
export { canonicalDumps, idempotencyKey, hashInputs, GENESIS_HASH } from "./hashing.js";
export { verifyReceiptChain } from "./receipts.js";
export { runDemo, demoPassed } from "./demo.js";

export const VERSION = "0.1.0";
