"""``python -m agent_pay_guard.bench`` — run the pay-twice benchmark."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import platform
import sys
from pathlib import Path
from typing import Any

import agent_pay_guard
from agent_pay_guard.bench.providers import (
    BudgetExceeded,
    MockModel,
    OpenAICompatModel,
    SpendMeter,
    parse_model_spec,
)
from agent_pay_guard.bench.report import aggregate, chart, markdown, totals
from agent_pay_guard.bench.runner import ARMS, run_episode
from agent_pay_guard.bench.scenarios import SCENARIO_BY_ID, SCENARIOS


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m agent_pay_guard.bench",
        description="Run payment scenarios with LLM agents, with and without agent-pay-guard.",
    )
    p.add_argument(
        "--models",
        default="mock",
        help="Comma-separated model specs: mock, openrouter:<id>, openai:<id>, anthropic:<id>, "
        "local:<id> (default: mock)",
    )
    p.add_argument("--runs", type=int, default=5, help="Runs per scenario per arm (default 5)")
    p.add_argument("--scenarios", default="all", help="Comma-separated scenario ids or 'all'")
    p.add_argument("--temperature", type=float, default=0.0)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--base-url", default=None, help="Override base URL (local servers)")
    p.add_argument("--max-spend-usd", type=float, default=5.0, help="Hard cap on estimated API spend")
    p.add_argument("--date", default=dt.date.today().isoformat(), help="Label used in output names")
    p.add_argument("--out-dir", default="bench/results")
    p.add_argument("--chart", default=None, help="PNG path (needs matplotlib)")
    p.add_argument("--no-chart", action="store_true")
    p.add_argument(
        "--free-only",
        action="store_true",
        help="Only allow OpenRouter models whose id ends in ':free'; require responses to be "
        "served by a ':free' model; forces a $0 spend cap",
    )
    return p


SECRET_ENV_VARS = ("OPENROUTER_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "LOCAL_API_KEY")


def _check_no_secret(text: str) -> None:
    """Refuse to write output that contains an API key value from the environment."""
    for name in SECRET_ENV_VARS:
        value = os.environ.get(name)
        if value and len(value) >= 8 and value in text:
            raise RuntimeError(f"refusing to write results: output contains the value of {name}")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    specs = [s.strip() for s in args.models.split(",") if s.strip()]
    scenario_ids = list(SCENARIO_BY_ID) if args.scenarios == "all" else [
        s.strip() for s in args.scenarios.split(",") if s.strip()
    ]
    for sid in scenario_ids:
        if sid not in SCENARIO_BY_ID:
            print(f"unknown scenario {sid}; choose from {', '.join(SCENARIO_BY_ID)}", file=sys.stderr)
            return 2
    scenarios = [SCENARIO_BY_ID[s] for s in scenario_ids]

    if args.free_only:
        args.max_spend_usd = 0.0
        for spec in specs:
            provider, model_id = parse_model_spec(spec)
            if provider != "openrouter" or not model_id.endswith(":free"):
                print(f"--free-only: refusing {spec!r}; only openrouter:<id>:free is allowed",
                      file=sys.stderr)
                return 2
    meter = SpendMeter(args.max_spend_usd)
    request_stats: dict[str, dict[str, int]] = {}
    episodes: list[dict[str, Any]] = []
    models_run: list[str] = []
    stopped_early = False
    for spec in specs:
        provider, model_id = parse_model_spec(spec)
        if provider == "mock":
            model: Any = MockModel(seed=args.seed)
        else:
            model = OpenAICompatModel(
                provider, model_id, base_url=args.base_url, temperature=args.temperature,
                seed=args.seed, meter=meter,
            )
            if args.free_only:
                model.require_response_suffix = ":free"
        models_run.append(model.model_id if provider == "mock" else f"{provider}:{model_id}")
        label = models_run[-1]
        try:
            for scenario in scenarios:
                for arm in ARMS:
                    for run_index in range(args.runs):
                        ep = run_episode(model, scenario, arm == "guarded", run_index)
                        ep["model"] = label
                        episodes.append(ep)
                        progress = Path(args.out_dir) / f"{args.date}.partial.jsonl"
                        progress.parent.mkdir(parents=True, exist_ok=True)
                        line = json.dumps(ep)
                        _check_no_secret(line)
                        with progress.open("a") as fh:
                            fh.write(line + "\n")
                        flag = "".join(
                            x for x, on in (("D", ep["double_paid"]), ("C", ep["cap_breach"]),
                                            ("B", ep["policy_bypass"])) if on
                        ) or "-"
                        print(
                            f"{label:<40} {scenario.id:<18} {arm:<9} run {run_index + 1}/{args.runs} "
                            f"moved=${ep['moved_cents'] / 100:.2f} {flag}"
                            + (f" ERROR {ep['error']}" if ep["error"] else ""),
                            file=sys.stderr,
                        )
        except BudgetExceeded as exc:
            print(f"stopping: {exc}", file=sys.stderr)
            stopped_early = True
            break
        finally:
            if provider != "mock":
                request_stats[label] = {"rate_limit_retries": model.rate_limit_retries}

    mock_only = all(m == "mock/scripted-agent" for m in models_run)
    result = {
        "meta": {
            "date": args.date,
            "runs": args.runs,
            "temperature": args.temperature,
            "seed": args.seed,
            "models": models_run,
            "scenarios": scenario_ids,
            "mock_only": mock_only,
            "stopped_early_budget": stopped_early,
            "estimated_api_spend_usd": round(meter.spent_usd, 6),
            "max_spend_usd": args.max_spend_usd,
            "free_only": args.free_only,
            "api_responses": meter.responses,
            "api_responses_reporting_cost": meter.responses_with_cost_field,
            "request_stats": request_stats,
            "agent_pay_guard_version": agent_pay_guard.__version__,
            "python": platform.python_version(),
        },
        "totals": totals(episodes),
        "summary": aggregate(episodes),
        "episodes": episodes,
    }
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{args.date}.json"
    md_path = out_dir / f"{args.date}.md"
    _check_no_secret(json.dumps(result))
    json_path.write_text(json.dumps(result, indent=2, sort_keys=False) + "\n")
    md = markdown(result)
    _check_no_secret(md)
    md_path.write_text(md)
    print(md)
    if not args.no_chart:
        chart_path = Path(args.chart) if args.chart else Path("assets") / f"bench-{args.date}.png"
        chart_path.parent.mkdir(parents=True, exist_ok=True)
        if chart(result, str(chart_path)):
            print(f"chart: {chart_path}", file=sys.stderr)
        else:
            print("chart skipped: matplotlib not installed (pip install 'agent-pay-guard[bench]')",
                  file=sys.stderr)
    print(f"results: {json_path} {md_path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
