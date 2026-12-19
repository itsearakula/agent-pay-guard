from __future__ import annotations

from pathlib import Path

import pytest

from agent_pay_guard import PayGuard, SpendPolicy


@pytest.fixture
def policy() -> SpendPolicy:
    return SpendPolicy(
        max_per_action_cents=50_000,
        max_per_run_cents=20_000,
        max_daily_cents=40_000,
        approval_threshold_cents=25_000,
        currency="USD",
    )


@pytest.fixture
def guard(tmp_path: Path, policy: SpendPolicy) -> PayGuard:
    instance = PayGuard(
        db_path=tmp_path / "ledger.sqlite",
        hmac_secret="test-hmac-secret",
        policy=policy,
        agent_id="test-agent",
        run_id="test-run",
        inflight_wait_s=2.0,
    )
    yield instance
    instance.close()
