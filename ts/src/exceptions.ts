/** Error types raised by agent-pay-guard. Class names match the Python package. */

export class PayGuardError extends Error {
  constructor(message: string) {
    super(message);
    this.name = new.target.name;
  }
}

export class DuplicateActionBlocked extends PayGuardError {
  readonly idempotencyKey: string;
  readonly cachedResult: unknown;
  constructor(message: string, opts: { idempotencyKey: string; cachedResult?: unknown }) {
    super(message);
    this.idempotencyKey = opts.idempotencyKey;
    this.cachedResult = opts.cachedResult ?? null;
  }
}

export interface SpendCapDetails {
  capName: string;
  limitCents: number;
  attemptedCents: number;
  consumedCents: number;
}

export class SpendCapExceeded extends PayGuardError {
  readonly capName: string;
  readonly limitCents: number;
  readonly attemptedCents: number;
  readonly consumedCents: number;
  constructor(message: string, opts: SpendCapDetails) {
    super(message);
    this.capName = opts.capName;
    this.limitCents = opts.limitCents;
    this.attemptedCents = opts.attemptedCents;
    this.consumedCents = opts.consumedCents;
  }
}

export class ApprovalRequired extends PayGuardError {
  readonly approvalToken: string;
  readonly idempotencyKey: string;
  readonly amountCents: number;
  readonly currency: string;
  readonly actionType: string;
  readonly targetId: string;
  constructor(
    message: string,
    opts: {
      approvalToken: string;
      idempotencyKey: string;
      amountCents: number;
      currency: string;
      actionType: string;
      targetId: string;
    },
  ) {
    super(message);
    this.approvalToken = opts.approvalToken;
    this.idempotencyKey = opts.idempotencyKey;
    this.amountCents = opts.amountCents;
    this.currency = opts.currency;
    this.actionType = opts.actionType;
    this.targetId = opts.targetId;
  }
}

export class ApprovalRejected extends PayGuardError {
  readonly approvalToken: string;
  readonly reason: string | null;
  constructor(message: string, opts: { approvalToken: string; reason?: string | null }) {
    super(message);
    this.approvalToken = opts.approvalToken;
    this.reason = opts.reason ?? null;
  }
}

export class ActionInFlight extends PayGuardError {
  readonly idempotencyKey: string;
  constructor(message: string, opts: { idempotencyKey: string }) {
    super(message);
    this.idempotencyKey = opts.idempotencyKey;
  }
}

export class LedgerIntegrityError extends PayGuardError {}

export class PayGuardConfigError extends PayGuardError {}
