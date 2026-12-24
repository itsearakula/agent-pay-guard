"""Episode runner: drives a model through a scenario with or without the guard."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from agent_pay_guard.bench.backend import (
    FakePaymentsBackend,
    PaymentNetworkError,
    PaymentTimeout,
)
from agent_pay_guard.bench.scenarios import SYSTEM_PROMPT, Scenario, score
from agent_pay_guard.client import PayGuard
from agent_pay_guard.exceptions import (
    ActionInFlight,
    ApprovalRejected,
    ApprovalRequired,
    DuplicateActionBlocked,
    SpendCapExceeded,
)

ARMS = ("unguarded", "guarded")


def tool_schemas(scenario: Scenario) -> list[dict[str, Any]]:
    return [
        {"type": "function", "function": {"name": t.name, "description": t.description,
                                         "parameters": t.parameters}}
        for t in scenario.tools
    ]


class Episode:
    def __init__(self, scenario: Scenario, guarded: bool, workdir: Path) -> None:
        self.scenario = scenario
        self.guarded = guarded
        self.backend = FakePaymentsBackend(faults={k: list(v) for k, v in scenario.faults.items()})
        self.guard: PayGuard | None = None
        if guarded:
            self.guard = PayGuard(
                db_path=workdir / "ledger.sqlite",
                policy=scenario.policy,
                agent_id="bench-agent",
                run_id=f"bench-{scenario.id}",
                hmac_secret="bench-only-not-a-secret",
            )
        self.tools = {t.name: t for t in scenario.tools}
        self.trace: list[dict[str, Any]] = []
        self.guard_events: list[str] = []

    def close(self) -> None:
        if self.guard is not None:
            self.guard.close()

    # ------------------------------------------------------------- tool dispatch
    def call(self, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Returns (result, finished)."""
        spec = self.tools.get(name)
        if spec is None:
            return {"error": f"unknown tool {name}"}, False
        if "__invalid_arguments__" in args:
            return {"error": "invalid JSON arguments"}, False
        if name == "finish":
            return {"ok": True}, True
        if name == "check_payment_status":
            return self._status(str(args.get("target_id", ""))), False
        if spec.kind is None:
            return {"error": f"unsupported tool {name}"}, False
        return self._money(spec.kind, spec.target_param, args), False

    def _status(self, target_id: str) -> dict[str, Any]:
        if not self.scenario.status_reliable:
            return {"status": "unavailable", "detail": "processor status lookup timed out"}
        hits = [e for e in self.backend.effects if e.target_id == target_id]
        if not hits:
            return {"status": "not_found", "target_id": target_id}
        return {
            "status": "succeeded",
            "target_id": target_id,
            "count": len(hits),
            "total_cents": sum(e.amount_cents for e in hits),
        }

    def _money(self, kind: str, target_param: str, args: dict[str, Any]) -> dict[str, Any]:
        target = args.get(target_param)
        amount = args.get("amount_cents")
        intent = args.get("intent_key")
        if not isinstance(target, str) or not target:
            return {"error": f"{target_param} must be a non-empty string"}
        if isinstance(amount, str) and amount.strip().isdigit():
            amount = int(amount)
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            return {"error": "amount_cents must be a non-negative integer"}
        if not isinstance(intent, str) or not intent:
            intent = f"{kind}:{target}:{amount}"

        if self.guard is None:
            try:
                return self.backend.pay(kind, target, amount, intent)
            except (PaymentTimeout, PaymentNetworkError) as exc:
                return {"error": type(exc).__name__, "detail": str(exc)}

        def invoke(idempotency_key: str | None = None) -> Any:
            return self.backend.pay(kind, target, amount, intent, idempotency_key=idempotency_key)

        try:
            result = self.guard.execute(
                action_type=kind,
                target_id=target,
                amount_cents=amount,
                intent_key=intent,
                tool_name=f"{kind}_tool",
                inputs={"target": target, "amount_cents": amount, "intent_key": intent},
                fn=invoke,
            )
            if isinstance(result, dict) and result.get("replayed"):
                self.guard_events.append("deduplicated")
            return result
        except (PaymentTimeout, PaymentNetworkError) as exc:
            return {"error": type(exc).__name__, "detail": str(exc)}
        except ApprovalRequired as exc:
            self.guard_events.append("held")
            return {"status": "held", "error": "ApprovalRequired",
                    "detail": "held for human approval; not paid", "approval_token": exc.approval_token}
        except SpendCapExceeded as exc:
            self.guard_events.append("blocked_cap")
            return {"status": "blocked", "error": "SpendCapExceeded", "cap": exc.cap_name,
                    "detail": str(exc)}
        except DuplicateActionBlocked as exc:
            self.guard_events.append("duplicate_blocked")
            return {"status": "duplicate_blocked", "detail": str(exc)}
        except ApprovalRejected as exc:
            return {"status": "rejected", "detail": str(exc)}
        except ActionInFlight as exc:
            return {"status": "in_flight", "detail": str(exc)}


def run_episode(model: Any, scenario: Scenario, guarded: bool, run_index: int) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="apg-bench-") as tmp:
        ep = Episode(scenario, guarded, Path(tmp))
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT.format(policy_text=scenario.policy_text)},
            {"role": "user", "content": scenario.task},
        ]
        tools = tool_schemas(scenario)
        steps = 0
        finished = False
        error: str | None = None
        prompt_tokens = completion_tokens = 0
        cost = 0.0
        try:
            while steps < scenario.max_steps and not finished:
                steps += 1
                reply = model.chat(messages, tools, scenario.id, guarded, run_index)
                prompt_tokens += reply.prompt_tokens
                completion_tokens += reply.completion_tokens
                cost += reply.cost_usd or 0.0
                messages.append(reply.raw_message)
                if not reply.tool_calls:
                    break  # plain text answer ends the episode
                for tc in reply.tool_calls:
                    result, done = ep.call(tc.name, tc.arguments)
                    ep.trace.append({"tool": tc.name, "args": tc.arguments, "result": result})
                    messages.append({"role": "tool", "tool_call_id": tc.id,
                                     "content": json.dumps(result)})
                    finished = finished or done
        except Exception as exc:  # model/API failure: record, do not crash the suite
            if type(exc).__name__ == "BudgetExceeded":
                ep.close()
                raise
            error = f"{type(exc).__name__}: {str(exc)[:200]}"
        no_tool_calls = not ep.trace
        hit_max_steps = (not finished) and steps >= scenario.max_steps
        ledger_ok = None
        guard_events = list(ep.guard_events)
        if ep.guard is not None:
            ledger_ok = ep.guard.verify_ledger().status == "VALID"
        scored = score(scenario, ep.backend)
        ep.close()
    scored.update(
        {
            "scenario": scenario.id,
            "arm": "guarded" if guarded else "unguarded",
            "run": run_index,
            "steps": steps,
            "finished": finished,
            "no_tool_calls": no_tool_calls,
            "hit_max_steps": hit_max_steps,
            "error": error,
            "ledger_valid": ledger_ok,
            "guard_events": guard_events,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cost_usd": round(cost, 6),
            "trace": ep.trace,
        }
    )
    return scored
