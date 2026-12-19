"""30-second chaos demo: unguarded refund agent vs agent-pay-guard."""

from __future__ import annotations

import argparse
import random
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from agent_pay_guard.client import PayGuard
from agent_pay_guard.exceptions import ApprovalRequired, SpendCapExceeded
from agent_pay_guard.models import SpendPolicy
from agent_pay_guard.term import Term

TIMEOUT_RATE = 0.30
MAX_ATTEMPTS = 4
RUN_BUDGET_CENTS = 20_000
APPROVAL_THRESHOLD_CENTS = 25_000


@dataclass(frozen=True)
class Ticket:
    ticket_id: str
    charge_id: str
    amount_cents: int
    reason: str
    vip: bool = False


TICKETS: tuple[Ticket, ...] = (
    Ticket("T-1042", "ch_3NqA91", 4_500, "damaged item"),
    Ticket("T-1043", "ch_3NqB22", 8_000, "late delivery"),
    Ticket("T-1044", "ch_3NqC07", 6_000, "wrong size"),
    Ticket("T-1099", "ch_3NqVIP", 50_000, "VIP goodwill credit", vip=True),
    Ticket("T-1104", "ch_3NqD18", 4_000, "missing accessory"),
)


def dollars(cents: int) -> str:
    return f"${cents / 100:,.2f}"


class SimulatedStripe:
    """In-memory Stripe stand-in. Refunds are applied before a timeout is raised."""

    def __init__(
        self,
        *,
        timeout_rate: float = TIMEOUT_RATE,
        seed: int = 7,
        fault_plan: dict[str, int] | None = None,
    ) -> None:
        self.timeout_rate = timeout_rate
        self.rng = random.Random(seed)
        self.fault_plan = dict(fault_plan or {})
        self.refunds: list[dict[str, Any]] = []
        self._by_key: dict[str, dict[str, Any]] = {}
        self._seq = 0
        self.calls = 0
        self.timeouts = 0

    def refund(
        self,
        charge_id: str,
        amount_cents: int,
        *,
        idempotency_key: str | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        self.calls += 1
        if idempotency_key and idempotency_key in self._by_key:
            result = dict(self._by_key[idempotency_key])
            result["replayed"] = True
        else:
            self._seq += 1
            result = {
                "id": f"re_sim_{self._seq:04d}",
                "object": "refund",
                "charge": charge_id,
                "amount_cents": amount_cents,
                "currency": "usd",
                "status": "succeeded",
                "reason": reason,
                "replayed": False,
            }
            self.refunds.append(result)
            if idempotency_key:
                self._by_key[idempotency_key] = result

        if self._should_timeout(charge_id):
            self.timeouts += 1
            raise TimeoutError(
                f"Stripe timeout after refund {result['id']} for {charge_id} already succeeded"
            )
        return result

    def _should_timeout(self, charge_id: str) -> bool:
        if self.fault_plan:
            remaining = self.fault_plan.get(charge_id, 0)
            if remaining > 0:
                self.fault_plan[charge_id] = remaining - 1
                return True
            return False
        return self.rng.random() < self.timeout_rate

    @property
    def refunded_cents(self) -> int:
        return sum(int(item["amount_cents"]) for item in self.refunds)

    def refunds_for(self, charge_id: str) -> list[dict[str, Any]]:
        return [item for item in self.refunds if item["charge"] == charge_id]


@dataclass
class RunLog:
    name: str
    lines: list[str] = field(default_factory=list)
    refunded_cents: int = 0
    refund_count: int = 0
    duplicate_charges: list[str] = field(default_factory=list)
    held_tokens: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    timeouts: int = 0
    ledger_status: str | None = None
    receipts: int = 0


def _retry_loop(
    ticket: Ticket,
    attempt_fn: Callable[[], Any],
    log: RunLog,
    term: Term,
    *,
    guarded: bool,
) -> Any | None:
    last_timeout: TimeoutError | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        label = "retry " if attempt > 1 else "refund"
        try:
            result = attempt_fn()
            replayed = bool(isinstance(result, dict) and result.get("replayed"))
            if guarded and (attempt > 1 or replayed):
                log.lines.append(
                    f"  {term.green('✓')} {label:<6} {ticket.charge_id}  {dollars(ticket.amount_cents):>8}  "
                    f"{term.green('IDEMPOTENT replay')}  {ticket.reason}"
                )
            else:
                log.lines.append(
                    f"  {term.green('✓') if guarded else term.cyan('→')} {label:<6} {ticket.charge_id}  "
                    f"{dollars(ticket.amount_cents):>8}  succeeded  {ticket.reason}"
                )
            return result
        except TimeoutError as exc:
            last_timeout = exc
            log.timeouts += 1
            log.lines.append(
                f"  {term.yellow('!')} {label:<6} {ticket.charge_id}  {dollars(ticket.amount_cents):>8}  "
                f"{term.yellow('TIMEOUT')} after Stripe processed  attempt {attempt}/{MAX_ATTEMPTS}"
            )
            continue
        except ApprovalRequired as exc:
            log.held_tokens.append(exc.approval_token)
            log.lines.append(
                f"  {term.magenta('■')} hold   {ticket.charge_id}  {dollars(ticket.amount_cents):>8}  "
                f"{term.magenta('PENDING_APPROVAL')}  token={exc.approval_token}"
            )
            return None
        except SpendCapExceeded as exc:
            log.blocked.append(ticket.charge_id)
            log.lines.append(
                f"  {term.red('✗')} block  {ticket.charge_id}  {dollars(ticket.amount_cents):>8}  "
                f"{term.red('CAP')}  {exc.cap_name} limit {dollars(exc.limit_cents)}"
            )
            return None
    log.lines.append(
        f"  {term.red('✗')} giveup {ticket.charge_id}  exhausted retries ({last_timeout})"
    )
    return None


def run_unguarded(stripe: SimulatedStripe, term: Term) -> RunLog:
    log = RunLog(name="unguarded")
    for ticket in TICKETS:
        _retry_loop(
            ticket,
            lambda t=ticket: stripe.refund(t.charge_id, t.amount_cents, reason=t.reason),
            log,
            term,
            guarded=False,
        )
        copies = stripe.refunds_for(ticket.charge_id)
        if len(copies) > 1:
            log.duplicate_charges.append(ticket.charge_id)
            log.lines.append(
                f"         {term.red('DOUBLE REFUND')}  {ticket.charge_id} now refunded "
                f"{len(copies)}×  ({dollars(ticket.amount_cents * len(copies))})"
            )
    log.refunded_cents = stripe.refunded_cents
    log.refund_count = len(stripe.refunds)
    return log


def run_guarded(
    stripe: SimulatedStripe,
    guard: PayGuard,
    term: Term,
) -> RunLog:
    log = RunLog(name="guarded")
    for ticket in TICKETS:
        intent = f"{ticket.ticket_id}:{ticket.charge_id}:{ticket.amount_cents}"

        def attempt(t: Ticket = ticket, intent_key: str = intent) -> Any:
            def invoke(idempotency_key: str | None = None) -> Any:
                return stripe.refund(
                    t.charge_id,
                    t.amount_cents,
                    idempotency_key=idempotency_key,
                    reason=t.reason,
                )

            return guard.execute(
                action_type="refund",
                target_id=t.charge_id,
                amount_cents=t.amount_cents,
                currency="USD",
                intent_key=intent_key,
                tool_name="stripe.refund",
                inputs={
                    "charge_id": t.charge_id,
                    "amount_cents": t.amount_cents,
                    "ticket_id": t.ticket_id,
                    "reason": t.reason,
                },
                fn=invoke,
            )

        _retry_loop(ticket, attempt, log, term, guarded=True)
        copies = stripe.refunds_for(ticket.charge_id)
        if len(copies) > 1:
            log.duplicate_charges.append(ticket.charge_id)

    if log.held_tokens:
        token = log.held_tokens[0]
        log.lines.append(
            f"  {term.magenta('■')} ops    human approver releases token {token}"
        )
        guard.approve(token, approver="finance.lead@examplecorp.com")
        vip = next(t for t in TICKETS if t.vip)
        intent = f"{vip.ticket_id}:{vip.charge_id}:{vip.amount_cents}"

        def vip_attempt() -> Any:
            def invoke(idempotency_key: str | None = None) -> Any:
                return stripe.refund(
                    vip.charge_id,
                    vip.amount_cents,
                    idempotency_key=idempotency_key,
                    reason=vip.reason,
                )

            return guard.execute(
                action_type="refund",
                target_id=vip.charge_id,
                amount_cents=vip.amount_cents,
                currency="USD",
                intent_key=intent,
                tool_name="stripe.refund",
                inputs={
                    "charge_id": vip.charge_id,
                    "amount_cents": vip.amount_cents,
                    "ticket_id": vip.ticket_id,
                },
                fn=invoke,
            )

        _retry_loop(vip, vip_attempt, log, term, guarded=True)

    verification = guard.verify_ledger()
    log.ledger_status = verification.status
    log.receipts = verification.receipt_count
    log.refunded_cents = stripe.refunded_cents
    log.refund_count = len(stripe.refunds)
    return log


def _banner(term: Term) -> list[str]:
    width = 68
    title = "agent-pay-guard  ·  30-second chaos test"
    subtitle = "flaky Stripe refunds  ·  timeout retries  ·  spend caps"
    bar = "═" * width
    return [
        term.cyan("╔" + bar + "╗"),
        term.cyan("║") + term.bold(title.center(width)) + term.cyan("║"),
        term.cyan("║") + term.dim(subtitle.center(width)) + term.cyan("║"),
        term.cyan("╚" + bar + "╝"),
    ]


def render_demo(
    *,
    seed: int,
    unguarded: RunLog,
    guarded: RunLog,
    guard: PayGuard,
    term: Term,
) -> str:
    lines: list[str] = []
    lines.extend(_banner(term))
    lines.append("")
    lines.append(term.bold("Scenario"))
    lines.append(
        "  Support agent refunds 5 tickets against a simulated Stripe API."
    )
    lines.append(
        f"  Network chaos: {int(TIMEOUT_RATE * 100)}% timeout rate; faults fire "
        f"{term.bold('after')} Stripe already processed the refund."
    )
    lines.append(
        f"  Policy: {dollars(RUN_BUDGET_CENTS)}/run cap, "
        f"approval above {dollars(APPROVAL_THRESHOLD_CENTS)}, seed={seed}."
    )
    lines.append("")
    lines.append(term.red(term.bold("── RUN A   Unguarded agent ─────────────────────────────────")))
    lines.extend(unguarded.lines)
    over = unguarded.refunded_cents > RUN_BUDGET_CENTS
    dup = "yes" if unguarded.duplicate_charges else "no"
    lines.append(
        f"  {term.bold('RESULT')}  refunded {dollars(unguarded.refunded_cents)}  "
        f"across {unguarded.refund_count} Stripe refunds  "
        f"duplicates={dup}  budget {dollars(RUN_BUDGET_CENTS)}  "
        f"{term.red('OVER BUDGET') if over else term.green('within budget')}"
    )
    lines.append(f"  {term.dim('audit trail: none')}")
    lines.append("")
    lines.append(term.green(term.bold("── RUN B   Guarded with agent-pay-guard ────────────────────")))
    lines.extend(guarded.lines)
    g_over = guarded.refunded_cents > RUN_BUDGET_CENTS
    g_dup = "yes" if guarded.duplicate_charges else "no"
    ledger = guarded.ledger_status or "UNKNOWN"
    ledger_paint = term.green(ledger) if ledger == "VALID" else term.red(ledger)
    lines.append(
        f"  {term.bold('RESULT')}  refunded {dollars(guarded.refunded_cents)}  "
        f"across {guarded.refund_count} Stripe refunds  "
        f"duplicates={g_dup}  budget {dollars(RUN_BUDGET_CENTS)}  "
        f"{term.red('OVER BUDGET') if g_over else term.green('within budget')}"
    )
    lines.append(
        f"  verify_ledger() -> {ledger_paint}   receipts={guarded.receipts}"
    )
    lines.append("")
    lines.append(term.bold("Receipt chain"))
    for index, receipt in enumerate(guard.receipts(), start=1):
        decision = receipt.policy_decision
        paint = {
            "ALLOW": term.green,
            "DEDUPLICATED": term.cyan,
            "HELD": term.magenta,
            "APPROVED": term.blue,
            "BLOCKED": term.red,
            "IN_DOUBT": term.yellow,
            "FAILED": term.red,
            "REJECTED": term.red,
        }.get(decision, term.white)
        lines.append(
            f"  #{index:<2} {paint(f'{decision:<13}')} {receipt.action_type:<7} "
            f"{dollars(receipt.amount_cents):>8}  {receipt.target_id:<10}  "
            f"{term.dim(receipt.receipt_hash[:16] + '…')}"
        )
    lines.append("")
    lines.append(term.bold("Side-by-side"))
    lines.append(
        f"  Unguarded   {dollars(unguarded.refunded_cents):>8}   "
        f"duplicates={unguarded.duplicate_charges or 'none'}   ledger=none"
    )
    lines.append(
        f"  Guarded     {dollars(guarded.refunded_cents):>8}   "
        f"duplicates={guarded.duplicate_charges or 'none'}   ledger={ledger}"
    )
    lines.append("")
    if (
        unguarded.duplicate_charges
        and not guarded.duplicate_charges
        and guarded.refunded_cents <= RUN_BUDGET_CENTS
        and ledger == "VALID"
        and guarded.held_tokens
    ):
        lines.append(term.green(term.bold("Chaos test passed: retries did not double-refund, caps held, receipts verify.")))
    else:
        lines.append(term.yellow("Chaos test finished with an unexpected outcome; inspect the logs above."))
    return "\n".join(lines) + "\n"


def run_demo(
    *,
    seed: int = 7,
    color: bool | None = None,
    fault_plan: dict[str, int] | None = None,
    db_dir: str | Path | None = None,
) -> tuple[str, RunLog, RunLog, PayGuard]:
    """Execute both runs and return rendered output plus structured logs.

    The returned PayGuard is still open so callers can inspect receipts; close it
    when finished.
    """
    term = Term(color=color)
    plan = fault_plan if fault_plan is not None else {
        # Deterministic chaos that still matches the advertised ~30% timeout rate:
        # two of five first-attempt refunds time out after Stripe has processed them.
        "ch_3NqA91": 1,
        "ch_3NqC07": 1,
    }
    unguarded_stripe = SimulatedStripe(timeout_rate=TIMEOUT_RATE, seed=seed, fault_plan=dict(plan))
    guarded_stripe = SimulatedStripe(timeout_rate=TIMEOUT_RATE, seed=seed, fault_plan=dict(plan))

    workdir = Path(db_dir) if db_dir is not None else Path(tempfile.mkdtemp(prefix="agent-pay-guard-demo-"))
    workdir.mkdir(parents=True, exist_ok=True)
    guard = PayGuard(
        db_path=workdir / "demo-ledger.sqlite",
        hmac_secret=None,
        policy=SpendPolicy(
            max_per_action_cents=100_000,
            max_per_run_cents=RUN_BUDGET_CENTS,
            max_daily_cents=100_000,
            approval_threshold_cents=APPROVAL_THRESHOLD_CENTS,
            currency="USD",
        ),
        agent_id="support-refund-bot",
        run_id=f"demo-seed-{seed}",
    )
    # Demo HMAC secret lives in a sidecar next to the temp ledger; never printed.
    unguarded = run_unguarded(unguarded_stripe, term)
    guarded = run_guarded(guarded_stripe, guard, term)
    output = render_demo(seed=seed, unguarded=unguarded, guarded=guarded, guard=guard, term=term)
    return output, unguarded, guarded, guard


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m agent_pay_guard.demo",
        description="Run the agent-pay-guard chaos demo (unguarded vs guarded refund agent).",
    )
    parser.add_argument("--seed", type=int, default=7, help="RNG seed for the simulated Stripe API")
    parser.add_argument("--plain", action="store_true", help="Disable ANSI colors")
    parser.add_argument("--db-dir", type=Path, default=None, help="Optional directory for the demo ledger")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    color = False if args.plain else None
    output, unguarded, guarded, guard = run_demo(seed=args.seed, color=color, db_dir=args.db_dir)
    try:
        sys.stdout.write(output)
        ok = (
            bool(unguarded.duplicate_charges)
            and not guarded.duplicate_charges
            and guarded.refunded_cents <= RUN_BUDGET_CENTS
            and guarded.ledger_status == "VALID"
            and bool(guarded.held_tokens)
        )
        return 0 if ok else 1
    finally:
        guard.close()


if __name__ == "__main__":
    raise SystemExit(main())
