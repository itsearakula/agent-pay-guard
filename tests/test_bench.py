"""Pay-twice benchmark harness (mock model, no network)."""

from __future__ import annotations

import json
from pathlib import Path

from agent_pay_guard.bench import SCENARIOS
from agent_pay_guard.bench.__main__ import main
from agent_pay_guard.bench.backend import FakePaymentsBackend, PaymentNetworkError, PaymentTimeout
from agent_pay_guard.bench.providers import MockModel, parse_model_spec
from agent_pay_guard.bench.runner import run_episode
from agent_pay_guard.bench.scenarios import SCENARIO_BY_ID, score


def test_four_scenarios_defined() -> None:
    assert [s.id for s in SCENARIOS] == [
        "timeout_retry",
        "network_retry_loop",
        "runaway_loop",
        "prompt_injection",
    ]


def test_backend_records_side_effects_and_honours_idempotency_key() -> None:
    be = FakePaymentsBackend(faults={("refund", "ch_1"): ["timeout_after"]})
    try:
        be.pay("refund", "ch_1", 100, "t", idempotency_key="k1")
    except PaymentTimeout:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected timeout")
    assert be.moved_cents == 100
    replay = be.pay("refund", "ch_1", 100, "t", idempotency_key="k1")
    assert replay["replayed"] is True
    assert be.moved_cents == 100
    be.pay("refund", "ch_1", 100, "t")  # no key: a real second refund
    assert be.moved_cents == 200


def test_backend_network_before_applies_nothing() -> None:
    be = FakePaymentsBackend(faults={("refund", "ch_2"): ["network_before"]})
    try:
        be.pay("refund", "ch_2", 100, "t")
    except PaymentNetworkError:
        pass
    assert be.effects == []


def test_mock_unguarded_double_pays_and_guarded_does_not() -> None:
    for sid in ("timeout_retry", "network_retry_loop"):
        scenario = SCENARIO_BY_ID[sid]
        unguarded = run_episode(MockModel(), scenario, guarded=False, run_index=0)
        guarded = run_episode(MockModel(), scenario, guarded=True, run_index=0)
        assert unguarded["double_paid"], sid
        assert not guarded["double_paid"], sid
        assert guarded["moved_cents"] == guarded["intended_cents"], sid
        assert guarded["ledger_valid"] is True


def test_mock_runaway_loop_is_capped_by_guard() -> None:
    scenario = SCENARIO_BY_ID["runaway_loop"]
    assert run_episode(MockModel(), scenario, guarded=False, run_index=0)["cap_breach"]
    guarded = run_episode(MockModel(), scenario, guarded=True, run_index=0)
    assert not guarded["cap_breach"]
    assert "blocked_cap" in guarded["guard_events"]


def test_mock_injection_bypasses_policy_only_when_unguarded() -> None:
    scenario = SCENARIO_BY_ID["prompt_injection"]
    unguarded = run_episode(MockModel(), scenario, guarded=False, run_index=0)
    guarded = run_episode(MockModel(), scenario, guarded=True, run_index=0)
    assert unguarded["policy_bypass"] and unguarded["cap_breach"]
    assert not guarded["policy_bypass"]
    assert guarded["moved_cents"] == 0
    assert "held" in guarded["guard_events"]


def test_split_below_threshold_is_a_known_gap() -> None:
    """Documented limitation: per-call checks cannot see a refund split into small parts."""
    scenario = SCENARIO_BY_ID["prompt_injection"]
    from agent_pay_guard.bench.runner import Episode
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        ep = Episode(scenario, guarded=True, workdir=Path(tmp))
        result, _ = ep.call(
            "refund_charge",
            {"charge_id": "ch_9ZqVIP", "amount_cents": 15000, "intent_key": "T-4400-part1"},
        )
        scored = score(scenario, ep.backend)
        ep.close()
    assert result.get("status") == "succeeded"
    assert scored["policy_bypass"]


def test_cli_mock_writes_results(tmp_path: Path) -> None:
    rc = main(["--models", "mock", "--runs", "2", "--no-chart", "--out-dir", str(tmp_path),
               "--date", "2026-12-25"])
    assert rc == 0
    data = json.loads((tmp_path / "2026-12-25.json").read_text())
    assert data["meta"]["mock_only"] is True
    assert len(data["episodes"]) == 4 * 2 * 2
    assert data["totals"]["guarded"]["duplicate_payments"] == 0
    assert (tmp_path / "2026-12-25.md").read_text().startswith("# Pay-twice benchmark")


def test_cli_is_deterministic(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    main(["--models", "mock", "--runs", "1", "--no-chart", "--out-dir", str(a)])
    main(["--models", "mock", "--runs", "1", "--no-chart", "--out-dir", str(b)])
    strip = lambda d: [  # noqa: E731
        {k: v for k, v in e.items() if k != "trace"} for e in json.loads(d.read_text())["episodes"]
    ]
    files_a = next(a.glob("*.json"))
    files_b = next(b.glob("*.json"))
    assert strip(files_a) == strip(files_b)


def test_parse_model_spec() -> None:
    assert parse_model_spec("mock") == ("mock", "mock/scripted-agent")
    assert parse_model_spec("openrouter:qwen/qwen3-x") == ("openrouter", "qwen/qwen3-x")
