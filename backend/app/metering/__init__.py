"""Metering: the one place every MCP tool call is checked against the plan, logged and counted for billing.

    gateway.call_tool → metering.metered(ctx, ToolCall(...), run) → quota check → run → one tool_calls row

- meter.py     `metered()`: the only way the gateway runs a tool. Decides status and whether the call is billable.
- quota.py     the plan's monthly call limit and account limit; reserves a slot so parallel calls can't overshoot.
- recorder.py  writes the tool_calls rows in the background without losing any: retries, and a spill file that
               is replayed on the next start when the database is unreachable.

A new platform or tool needs nothing here: the gateway resolves the tool to (platform, run) and hands it to
`metered()`. tests/test_metering.py runs every tool of every connector through the gateway and checks each one
is logged and counted.
"""

from app.metering.meter import ToolCall, metered
from app.metering.quota import enforce_plan
from app.metering.recorder import recorder

__all__ = ["ToolCall", "enforce_plan", "metered", "recorder"]
