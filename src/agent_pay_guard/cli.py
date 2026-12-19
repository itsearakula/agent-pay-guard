"""Command-line interface for agent-pay-guard."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent_pay_guard.client import PayGuard, verify_ledger
from agent_pay_guard.demo import main as demo_main
from agent_pay_guard.models import SpendPolicy


def _add_db(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--db",
        type=Path,
        default=Path(".agent-pay-guard") / "ledger.sqlite",
        help="SQLite ledger path (default: .agent-pay-guard/ledger.sqlite)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-pay-guard",
        description="Idempotency, spend caps, dual-control approvals, and signed receipts for agent payments.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="Run the 30-second unguarded vs guarded chaos test")
    demo.add_argument("--seed", type=int, default=7)
    demo.add_argument("--plain", action="store_true")
    demo.add_argument("--db-dir", type=Path, default=None)

    verify = sub.add_parser("verify", help="Verify the signed receipt chain")
    _add_db(verify)

    pending = sub.add_parser("pending", help="List actions waiting for dual-control approval")
    _add_db(pending)

    approve = sub.add_parser("approve", help="Approve a held action")
    _add_db(approve)
    approve.add_argument("token")
    approve.add_argument("--approver", required=True)

    reject = sub.add_parser("reject", help="Reject a held action")
    _add_db(reject)
    reject.add_argument("token")
    reject.add_argument("--approver", required=True)
    reject.add_argument("--reason", default="")

    receipts = sub.add_parser("receipts", help="Print the signed receipt chain as JSON")
    _add_db(receipts)

    return parser


def _open_guard(db: Path) -> PayGuard:
    return PayGuard(db_path=db, policy=SpendPolicy())


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "demo":
        demo_argv = ["--seed", str(args.seed)]
        if args.plain:
            demo_argv.append("--plain")
        if args.db_dir is not None:
            demo_argv.extend(["--db-dir", str(args.db_dir)])
        return demo_main(demo_argv)

    if args.command == "verify":
        result = verify_ledger(args.db)
        payload = {
            "status": result.status,
            "receipt_count": result.receipt_count,
            "errors": result.errors,
        }
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        return 0 if result.ok else 2

    guard = _open_guard(args.db)
    try:
        if args.command == "pending":
            rows = [
                {
                    "approval_token": row.approval_token,
                    "action_type": row.action_type,
                    "target_id": row.target_id,
                    "amount_cents": row.amount_cents,
                    "currency": row.currency,
                    "run_id": row.run_id,
                    "status": row.status,
                }
                for row in guard.pending()
            ]
            sys.stdout.write(json.dumps(rows, indent=2) + "\n")
            return 0
        if args.command == "approve":
            record = guard.approve(args.token, approver=args.approver)
            sys.stdout.write(
                json.dumps(
                    {
                        "status": record.status,
                        "approval_token": record.approval_token,
                        "approver": record.approver,
                        "idempotency_key": record.idempotency_key,
                    },
                    indent=2,
                )
                + "\n"
            )
            return 0
        if args.command == "reject":
            record = guard.reject(args.token, approver=args.approver, reason=args.reason)
            sys.stdout.write(
                json.dumps(
                    {
                        "status": record.status,
                        "approval_token": record.approval_token,
                        "approver": record.approver,
                        "reason": record.reject_reason,
                    },
                    indent=2,
                )
                + "\n"
            )
            return 0
        if args.command == "receipts":
            sys.stdout.write(
                json.dumps([receipt.to_dict() for receipt in guard.receipts()], indent=2) + "\n"
            )
            return 0
    finally:
        guard.close()

    parser.error(f"unknown command {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
