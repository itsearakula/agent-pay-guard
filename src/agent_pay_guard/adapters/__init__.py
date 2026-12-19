"""Optional drop-in adapters. None of these import heavyweight frameworks at module load."""

from agent_pay_guard.adapters.langgraph import guarded_payment_node
from agent_pay_guard.adapters.mcp import guarded_mcp_tool
from agent_pay_guard.adapters.openai_agents import guarded_function_tool

__all__ = [
    "guarded_payment_node",
    "guarded_mcp_tool",
    "guarded_function_tool",
]
