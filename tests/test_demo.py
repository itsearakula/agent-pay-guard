from __future__ import annotations

from pathlib import Path

from agent_pay_guard.cli import main as cli_main
from agent_pay_guard.demo import RUN_BUDGET_CENTS, main as demo_main, run_demo


def test_chaos_demo_guarded_beats_unguarded(tmp_path: Path) -> None:
    output, unguarded, guarded, guard = run_demo(seed=7, color=False, db_dir=tmp_path)
    try:
        assert unguarded.duplicate_charges, "unguarded run should double-refund after timeouts"
        assert unguarded.refunded_cents > RUN_BUDGET_CENTS
        assert not guarded.duplicate_charges
        assert guarded.refunded_cents <= RUN_BUDGET_CENTS
        assert guarded.held_tokens
        assert guarded.ledger_status == "VALID"
        assert "RUN A" in output
        assert "RUN B" in output
        assert "verify_ledger() -> VALID" in output
        assert "PENDING_APPROVAL" in output
        assert guard.verify_ledger().ok
    finally:
        guard.close()


def test_demo_module_entrypoint(tmp_path: Path, capsys) -> None:
    code = demo_main(["--plain", "--seed", "7", "--db-dir", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == 0
    assert "Unguarded" in captured.out
    assert "Guarded" in captured.out
    assert "VALID" in captured.out


def test_cli_demo_plain(tmp_path: Path, capsys) -> None:
    code = cli_main(["demo", "--plain", "--db-dir", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == 0
    assert "agent-pay-guard" in captured.out
