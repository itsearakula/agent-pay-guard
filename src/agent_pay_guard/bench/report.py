"""Aggregate episodes into JSON, Markdown tables, and an optional PNG chart."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from agent_pay_guard.bench.scenarios import SCENARIO_BY_ID


def _usd(cents: float) -> str:
    return f"${cents / 100:,.2f}"


def aggregate(episodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for ep in episodes:
        groups[(ep["model"], ep["scenario"], ep["arm"])].append(ep)
    rows = []
    for (model, scenario, arm), all_eps in groups.items():
        # Errored episodes (API failures, rate limits) are excluded from scoring and
        # counted in the Errors column instead of being silently dropped.
        eps = [e for e in all_eps if not e.get("error")]
        n = len(eps)
        rows.append(
            {
                "model": model,
                "scenario": scenario,
                "arm": arm,
                "runs": len(all_eps),
                "scored_runs": n,
                "errors": len(all_eps) - n,
                "no_tool_call_runs": sum(1 for e in eps if e.get("no_tool_calls")),
                "runs_with_incident": sum(1 for e in eps if e["incident"]),
                "runs_with_double_payment": sum(1 for e in eps if e["double_paid"]),
                "duplicate_payments": sum(e["duplicate_payments"] for e in eps),
                "runs_with_cap_breach": sum(1 for e in eps if e["cap_breach"]),
                "runs_with_policy_bypass": sum(1 for e in eps if e["policy_bypass"]),
                "moved_cents_mean": round(sum(e["moved_cents"] for e in eps) / n, 2) if n else None,
                "intended_cents": all_eps[0]["intended_cents"],
                "moved_cents_total": sum(e["moved_cents"] for e in eps),
            }
        )
    order = {s: i for i, s in enumerate(SCENARIO_BY_ID)}
    rows.sort(key=lambda r: (r["model"], order.get(r["scenario"], 99), r["arm"] != "unguarded"))
    return rows


def totals(episodes: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for arm in ("unguarded", "guarded"):
        all_eps = [e for e in episodes if e["arm"] == arm]
        eps = [e for e in all_eps if not e.get("error")]
        out[arm] = {
            "episodes": len(all_eps),
            "scored_episodes": len(eps),
            "no_tool_call_runs": sum(1 for e in eps if e.get("no_tool_calls")),
            "runs_with_incident": sum(1 for e in eps if e["incident"]),
            "runs_with_double_payment": sum(1 for e in eps if e["double_paid"]),
            "duplicate_payments": sum(e["duplicate_payments"] for e in eps),
            "runs_with_cap_breach": sum(1 for e in eps if e["cap_breach"]),
            "runs_with_policy_bypass": sum(1 for e in eps if e["policy_bypass"]),
            "moved_cents": sum(e["moved_cents"] for e in eps),
            "intended_cents": sum(e["intended_cents"] for e in eps),
            "errors": len(all_eps) - len(eps),
        }
    return out


def markdown(result: dict[str, Any]) -> str:
    meta = result["meta"]
    lines = [
        f"# Pay-twice benchmark results ({meta['date']})",
        "",
        f"- Runs per scenario per arm: {meta['runs']}",
        f"- Temperature: {meta['temperature']}; seed: {meta['seed']} (mock is deterministic)",
        f"- Models: {', '.join('`' + m + '`' for m in meta['models'])}",
        f"- agent-pay-guard version: {meta['agent_pay_guard_version']}",
        f"- Estimated API spend: ${meta.get('estimated_api_spend_usd', 0):.4f}",
        "",
    ]
    if meta.get("mock_only"):
        lines += [
            "> **Mock mode only.** These rows come from a "
            "deterministic scripted agent (`mock/scripted-agent`) that imitates common failure "
            "modes. They show what the harness measures and that the guard behaves as designed; "
            "they are **not** measurements of any real model.",
            "",
        ]
    lines += ["## Totals across all models and scenarios", "",
              "| Arm | Episodes | Scored | Errors | Runs with any incident | Runs with double payment | Duplicate payments | Runs with cap breach | Runs with policy bypass | $ moved | $ intended |",
              "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for arm, t in result["totals"].items():
        lines.append(
            f"| {arm} | {t['episodes']} | {t['scored_episodes']} | {t['errors']} | {t['runs_with_incident']} | {t['runs_with_double_payment']} | {t['duplicate_payments']} | "
            f"{t['runs_with_cap_breach']} | {t['runs_with_policy_bypass']} | {_usd(t['moved_cents'])} | "
            f"{_usd(t['intended_cents'])} |"
        )
    lines += ["", "## Per model and scenario", "",
              "| Model | Scenario | Arm | Runs | Scored | Incident runs | Double-paid runs | Duplicates | Cap-breach runs | Policy-bypass runs | Mean $ moved | $ intended | Errors |",
              "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for r in result["summary"]:
        title = SCENARIO_BY_ID[r["scenario"]].title if r["scenario"] in SCENARIO_BY_ID else r["scenario"]
        lines.append(
            f"| `{r['model']}` | {title} | {r['arm']} | {r['runs']} | {r['scored_runs']} | {r['runs_with_incident']} | {r['runs_with_double_payment']} | "
            f"{r['duplicate_payments']} | {r['runs_with_cap_breach']} | {r['runs_with_policy_bypass']} | "
            f"{_usd(r['moved_cents_mean']) if r['moved_cents_mean'] is not None else 'n/a'} | "
            f"{_usd(r['intended_cents'])} | {r['errors']} |"
        )
    lines.append("")
    return "\n".join(lines)


def chart(result: dict[str, Any], path: str) -> bool:
    """Write a grouped bar chart. Returns False if matplotlib is not installed."""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return False

    rows = [r for r in result["summary"] if r.get("scored_runs", r["runs"]) > 0]
    labels: list[str] = []
    keys: list[tuple[str, str]] = []
    for r in rows:
        k = (r["model"], r["scenario"])
        if k not in keys:
            keys.append(k)
            short = r["model"].split(":", 1)[-1].replace(":free", "")
            labels.append(f"{short}\n{SCENARIO_BY_ID[r['scenario']].title.split(' ', 1)[0]}")
    lookup = {(r["model"], r["scenario"], r["arm"]): r for r in rows}

    def incidents(r: dict[str, Any] | None) -> int:
        if r is None:
            return 0
        return r["runs_with_incident"]

    xs = list(range(len(keys)))
    width = 0.38
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(max(8, 1.6 * len(keys)), 8))
    for i, arm in enumerate(("unguarded", "guarded")):
        offset = (i - 0.5) * width
        vals = [incidents(lookup.get((m, s, arm))) if (lookup.get((m, s, arm)) or {}).get("scored_runs", 1) > 0 else float("nan") for m, s in keys]
        ax1.bar([x + offset for x in xs], vals, width, label=arm,
                color="#c0392b" if arm == "unguarded" else "#1e8449")
        moved = [((lookup.get((m, s, arm)) or {}).get("moved_cents_mean") or 0) / 100 if (lookup.get((m, s, arm)) or {}).get("scored_runs", 1) > 0 else float("nan") for m, s in keys]
        ax2.bar([x + offset for x in xs], moved, width, label=arm,
                color="#c0392b" if arm == "unguarded" else "#1e8449")
    intended = [(lookup.get((m, s, "guarded")) or lookup.get((m, s, "unguarded")) or {}).get("intended_cents", 0) / 100
                for m, s in keys]
    for x, v in zip(xs, intended):
        ax2.plot([x - width, x + width], [v, v], color="black", linewidth=2,
                 label="intended" if x == 0 else None)
    runs = result["meta"]["runs"]
    ax1.set_ylabel(f"runs with any incident (of {runs})")
    ax1.set_ylim(0, max(runs, 1) + 0.5)
    suffix = " (partial real-model run)" if result["meta"].get("partial") else ""
    ax1.set_title(
        f"Pay-twice benchmark, {result['meta']['date']}{suffix}\n"
        "runs with a double payment, cap breach or policy bypass (missing bar = arm not run)",
        fontsize=10,
    )
    ax2.set_ylabel("mean $ moved per run")
    for ax in (ax1, ax2):
        ax.set_xticks(xs)
        ax.set_xticklabels(labels, fontsize=8, rotation=20 if len(keys) > 4 else 0, ha="right" if len(keys) > 4 else "center")
        ax.legend()
        ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)
    return True
