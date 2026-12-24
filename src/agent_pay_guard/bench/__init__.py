"""Pay-twice benchmark harness for agent-pay-guard.

Run ``python -m agent_pay_guard.bench --help``. Uses only the standard library;
the chart needs the optional ``bench`` extra (matplotlib).
"""

from agent_pay_guard.bench.scenarios import SCENARIOS

__all__ = ["SCENARIOS"]
