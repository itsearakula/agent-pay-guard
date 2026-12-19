from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_pay_guard import ApprovalRequired, PayGuard, SpendPolicy
from agent_pay_guard.cli import main as cli_main


def test_cli_approve_reject_verify(tmp_path: Path, capsys) -> None:
    db = tmp_path / "cli.sqlite"
    guard = PayGuard(
        db_path=db,
        hmac_secret="test-hmac-secret",
        policy=SpendPolicy(approval_threshold_cents=1000, max_per_run_cents=50_000),
        run_id="cli-run",
    )
    try:
        with pytest.raises(ApprovalRequired) as exc:
            guard.execute(
                action_type="refund",
                target_id="ch_cli",
                amount_cents=2500,
                intent_key="cli-1",
                fn=lambda: {"ok": True},
            )
        token = exc.value.approval_token
    finally:
        guard.close()

    assert cli_main(["pending", "--db", str(db)]) == 0
    pending = json.loads(capsys.readouterr().out)
    assert pending[0]["approval_token"] == token

    assert cli_main(["approve", token, "--db", str(db), "--approver", "dana"]) == 0
    approved = json.loads(capsys.readouterr().out)
    assert approved["status"] == "APPROVED"

    assert cli_main(["verify", "--db", str(db)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "VALID"
    assert cli_main(["receipts", "--db", str(db)]) == 0
    receipts = json.loads(capsys.readouterr().out)
    assert receipts[0]["policy_decision"] == "HELD"
