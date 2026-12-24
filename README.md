# agent-pay-guard

![agent-pay-guard chaos demo — $830 unguarded double-refund vs $185 guarded with SQLite ledger](assets/demo.gif)

**Stop AI agents from silently moving money twice.** `agent-pay-guard` wraps Stripe refunds, payouts, charges, and invoice payments with a deterministic idempotency ledger, hard spend caps, dual-control approval holds, and a signed receipt chain you can verify after the fact.

Production agents built on LangGraph, the OpenAI Agents SDK, or MCP servers retry tool calls when the network times out. If Stripe already processed the refund, that retry becomes a second refund. Runaway loops blow through daily budgets. And when finance asks *why* the agent paid, there is often no tamper-evident trail.

## 30-second quickstart

```bash
pip install git+https://github.com/itsearakula/agent-pay-guard
agent-pay-guard demo
```

From a clone of this repository:

```bash
pip install -e ".[dev]"
python -m agent_pay_guard.demo
pytest
```

The demo runs a customer-support refund agent against a simulated Stripe API that times out **after** the refund has already been processed. Run A is unguarded and double-refunds. Run B is wrapped with `agent-pay-guard`, replays the original refund, holds a $500 VIP payout for approval, enforces the $200/run cap, and prints `verify_ledger() -> VALID`.

## What you get

| Control | Behavior |
| --- | --- |
| Idempotency ledger | SHA-256 of `(action_type, target_id, amount_cents, currency, intent_key)`. Timeout retries return the cached result (or raise `DuplicateActionBlocked`). |
| Spend caps | `max_per_action_cents`, `max_per_run_cents`, and `max_daily_cents` are enforced **before** the payment API is called. |
| Dual control | Amounts above `approval_threshold_cents` enter `PENDING_APPROVAL` with a structured token. Approve or reject from Python or the CLI. |
| Signed receipts | Every allow, replay, hold, and block appends an HMAC-SHA256 / SHA-256 hash-chained JSON receipt. `verify_ledger()` detects tampering. |

Runtime dependencies: Python 3.10+ standard library and SQLite. LangGraph, OpenAI Agents SDK, and MCP adapters are optional.

## Architecture

```mermaid
flowchart LR
    Agent["Agent runtime<br/>LangGraph / Agents SDK / MCP"] --> Guard["PayGuard / @pay_guard"]
    Guard --> Idem["Idempotency ledger<br/>SQLite"]
    Guard --> Caps["Spend and velocity caps"]
    Guard --> Hold["Dual-control approval hold"]
    Guard --> Receipts["Signed receipt chain"]
    Guard --> API["Payment API<br/>Stripe / ACH / payouts"]
    Idem --> Receipts
    Caps --> Receipts
    Hold --> Receipts
```

A money-moving call never reaches the payment API until the ledger, caps, and approval policy have all voted.

## Wrap a refund tool

```python
from agent_pay_guard import PayGuard, SpendPolicy, pay_guard

guard = PayGuard(
    db_path=".agent-pay-guard/ledger.sqlite",
    policy=SpendPolicy(
        max_per_action_cents=50_000,     # $500
        max_per_run_cents=20_000,        # $200
        max_daily_cents=100_000,         # $1,000
        approval_threshold_cents=25_000, # $250
    ),
    agent_id="support-refund-bot",
    run_id="run_2026_12_19",
)

@pay_guard(
    action_type="refund",
    target_arg="charge_id",
    amount_arg="amount_cents",
    intent_arg="intent_key",
    guard=guard,
)
def refund_charge(charge_id: str, amount_cents: int, intent_key: str, idempotency_key: str | None = None):
    # Pass idempotency_key through to Stripe so a timeout retry is safe downstream too.
    return stripe.Refund.create(
        charge=charge_id,
        amount=amount_cents,
        idempotency_key=idempotency_key,
    )
```

Amounts are always integer minor units (cents). Set `AGENT_PAY_GUARD_HMAC_SECRET` in production so receipt signatures are not generated locally.

## Approvals and verification

```python
from agent_pay_guard import ApprovalRequired

try:
    refund_charge("ch_vip", 50_000, "ticket-1099")
except ApprovalRequired as held:
    print(held.approval_token)  # appr_...

guard.approve(held.approval_token, approver="finance.lead@examplecorp.com")
refund_charge("ch_vip", 50_000, "ticket-1099")  # executes only if caps still allow it

assert guard.verify_ledger().status == "VALID"
```

CLI equivalents:

```bash
agent-pay-guard pending
agent-pay-guard approve appr_... --approver finance.lead@examplecorp.com
agent-pay-guard reject  appr_... --approver finance.lead@examplecorp.com --reason "out of policy"
agent-pay-guard verify
agent-pay-guard receipts
```

## Drop-in integrations

- [`examples/stripe_refund_tool.py`](examples/stripe_refund_tool.py) — decorator around a Stripe-style refund function
- [`examples/langgraph_payment_node.py`](examples/langgraph_payment_node.py) — LangGraph node that reads payment fields from graph state
- [`examples/mcp_payment_server.py`](examples/mcp_payment_server.py) — MCP tool handler wrapping an arguments mapping

```python
from agent_pay_guard.adapters.langgraph import guarded_payment_node
from agent_pay_guard.adapters.mcp import guarded_mcp_tool
from agent_pay_guard.adapters.openai_agents import guarded_function_tool
```

## Chaos demo

```bash
python -m agent_pay_guard.demo --plain
```

Expected shape of the result:

```
RUN A  Unguarded agent     refunded $830.00   duplicates=yes   OVER BUDGET
RUN B  Guarded             refunded $185.00   duplicates=no    within budget
verify_ledger() -> VALID
```

## Development

```bash
pip install -e ".[dev]"
pytest
python -m agent_pay_guard.demo
```

## License

MIT. See [LICENSE](LICENSE).
