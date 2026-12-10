"""`metered()`: the only way a tool runs. Every call, whatever the platform or tool, goes through it once:

1. the plan check (quota.slot): calls left this month, and the accounts the call names must be enabled;
2. the tool itself (`run`, supplied by the gateway for the platform);
3. one tool_calls row: who, which client, platform, tool, account, arguments, response (truncated, scrubbed),
   platform API calls, duration, status, and whether it is billable.

Billing counts billable rows. The rule, in one place (`_classify` and Outcome.billable):
- billable: the tool ran against the platform: it succeeded, or the platform returned an error;
- not billable: refused before running: plan limit ("blocked"), platform not connected or needing reconnect,
  invalid arguments, tool service unavailable, or a failure on our side ("error").

Calls that can't be routed at all (unknown tool, platform not connected) are logged with `refused()`.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from app.mcp.calls import Blocked, McpContext, Outcome, UserActionRequired, text_result
from app.mcp.tools_client import ToolsUnavailable
from app.metering import quota
from app.metering.recorder import recorder
from app.services import usage
from app.services.connections import ProviderError

log = logging.getLogger("venxr.metering")

Status = Literal["success", "error", "blocked"]


@dataclass(frozen=True)
class ToolCall:
    name: str  # as the AI called it, e.g. linkedin_ads_run_report
    platform: str | None  # meta | google | a key of SPECS; None when the tool is unknown
    args: dict[str, Any]


@dataclass
class _Result:
    result: dict[str, Any]
    status: Status
    billable: bool
    error: str | None = None
    upstream: list[Any] | None = None


def _classify(out: Outcome) -> _Result:
    """The tool ran: billable unless the runner says the platform never did the work (a refused login)."""
    return _Result(out.result, "error" if out.error else "success", out.billable, out.error, out.upstream_calls)


def _refusal(message: str, status: Status = "error") -> _Result:
    return _Result(text_result(message, True), status, False, message)


async def _run(name: str, run: Callable[[], Awaitable[Outcome]]) -> _Result:
    try:
        return _classify(await run())
    except UserActionRequired as e:  # not connected, reconnect, invalid arguments, account not enabled
        return _refusal(e.message, "blocked" if isinstance(e, Blocked) else "error")
    except (ProviderError, ToolsUnavailable) as e:
        return _refusal(getattr(e, "message", None) or str(e) or "The tool service is unavailable")
    except RuntimeError as e:  # a JSON-RPC error from the tool service
        return _refusal(str(e) or "Tool failed")
    except Exception as e:  # noqa: BLE001 - anything else: generic message, details in the log
        log.exception("tool %s failed (%s)", name, type(e).__name__)
        return _refusal("Something went wrong running this tool. Try again in a minute.")


async def metered(ctx: McpContext, call: ToolCall, run: Callable[[], Awaitable[Outcome]]) -> dict[str, Any]:
    """Runs one tool call under the plan's limits and records it. Returns the MCP tool result. Failures come back
    to the model as readable tool errors, never as protocol errors."""
    started = time.monotonic()
    platform = call.platform or "unknown"
    accounts = usage.accounts_in_args(call.args, platform)
    try:
        async with quota.slot(ctx.user_id, accounts, platform):
            res = await _run(call.name, run)
            _record(ctx, call, accounts, res, started)  # inside the slot: the call moves from running to queued
    except Blocked as e:  # the plan check refused it before running
        res = _refusal(e.message, "blocked")
        _record(ctx, call, accounts, res, started)
    return res.result


def refused(ctx: McpContext, call: ToolCall, message: str) -> dict[str, Any]:
    """A call that could not be routed to any tool (unknown name, platform not connected). Logged, not billed."""
    res = _refusal(message)
    _record(ctx, call, [], res, time.monotonic())
    return res.result


def _record(ctx: McpContext, call: ToolCall, accounts: list[str], res: _Result, started: float) -> None:
    duration = int((time.monotonic() - started) * 1000)
    body, size = usage.response_for_log(res.result.get("content"))
    recorder.record(
        {
            "user_id": ctx.user_id,
            "mcp_token_id": ctx.token_id,
            "oauth_token_id": ctx.oauth_token_id,
            "oauth_client": ctx.oauth_client,
            "auth_kind": ctx.auth_kind,
            "request_id": str(uuid.uuid4()),
            "tool_name": call.name[:200],
            "platform": call.platform,
            "status": res.status,
            "billable": res.billable,
            "duration_ms": duration,
            "error_message": usage.scrub(res.error)[:2000] if res.error else None,
            "arguments": usage.args_for_log(call.args),
            "client_user_agent": ctx.user_agent,
            "account_id": accounts[0] if accounts else None,
            "response_body": body,
            "response_bytes": size,
            "upstream_calls": res.upstream,
        }
    )
    log.info(
        "tool call user=%s platform=%s tool=%s status=%s billable=%s ms=%d",
        ctx.user_id,
        call.platform,
        call.name[:200],
        res.status,
        res.billable,
        duration,
    )
