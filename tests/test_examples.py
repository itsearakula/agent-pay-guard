from __future__ import annotations

import runpy
from pathlib import Path


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def test_stripe_example_runs(capsys) -> None:
    runpy.run_path(str(EXAMPLES / "stripe_refund_tool.py"), run_name="__main__")
    out = capsys.readouterr().out
    assert "stripe refund count: 1" in out
    assert "VALID" in out


def test_langgraph_example_runs(capsys) -> None:
    runpy.run_path(str(EXAMPLES / "langgraph_payment_node.py"), run_name="__main__")
    out = capsys.readouterr().out
    assert "VALID" in out


def test_mcp_example_runs(capsys) -> None:
    runpy.run_path(str(EXAMPLES / "mcp_payment_server.py"), run_name="__main__")
    out = capsys.readouterr().out
    assert "VALID" in out
