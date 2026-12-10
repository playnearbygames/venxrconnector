"""The describe contract: how a connector tells venxr about its platform, so nothing in venxr names a platform's levels,
labels, units, paging or listing tool.

Every ad connector has one read tool, `describe`, answering:
    {"label": "Display & Video 360", "color": "#34a853" | None, "icon": "<url or data URI>" | None,
     "money": "major" | "minor" | "micros",       # how its tools give money amounts (rupees, paise, micros)
     "paging": {"cursor_out": "next_after", "cursor_in": "after"} | None,   # how its listing tools page
     "levels": [{"key": "campaign", "label": "Campaign", "parent": None},
                {"key": "io", "label": "Insertion order", "parent": "campaign", "parent_field": "campaign_id"},
                ...],                             # top level first; parent_field: the item key holding the parent id
     "list": {"tool": "<its listing tool>",
              "inputs": {"account": "...", "level": "...", "parent": "...", "search": "...", "statuses": "...",
                         "cursor": "...", "limit": "..."},   # its own input names (leave out what it doesn't take);
                                                  # limit: rows per call (a picker asks for one page, not 500)
              "items": "<answer key of the list>", "id": "id", "name": "name", "status": "<item key>",
              "active": ["ACTIVE", ...],          # the status words that mean "live" (for "active only")
              "created": "<item key>" | None,     # when the item was made (ISO time or epoch): newest listed first
              "count": "<its counting tool>" | None},  # how many of a level by status, for the whole account: takes
                                                  # the same inputs (account, level, parent, search) and answers
                                                  # {counts: {status: n}} (None: the page counts what it loaded)
     "empty_fields": "omitted" | "null" | None,  # how its read tools give a field that has no value: left out of
                                                  # the object, or there as null/"" (None: not said)
     "defaults": {"<field>": "<what the platform does when it is left out>"} | None}
                                                  # settings the platform turns ON (or sets) when they are left out,
                                                  # so "left out" is that default, not "not set"; any other left-out
                                                  # setting keeps the empty_fields meaning

The listing tool is any read tool the connector already has; `list` says how to call it and read its answer.
A connector whose accounts differ in their levels (Amazon: seller profiles and DSP advertisers) lets describe take
the account (`account_id` and the account's own arguments) and answers for that account; without one it answers for
its usual kind of account.
empty_fields defaults to "omitted": kit/setup.py's S.obj leaves a field out when it has no value (None or ""), so in
a kit connector's setup objects an absent field asked for is an empty one. Pass "null" only for a connector whose
read tools always give every field they know.
describe_answer() builds and checks the answer; register() adds the tool to a kit Connector."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from kit import Context  # the request context a kit tool takes first (resolved by name: keep it here)

MONEY = ("major", "minor", "micros")
EMPTY = ("omitted", "null")
LIST_INPUTS = ("account", "level", "parent", "search", "statuses", "cursor", "limit")


def describe_answer(*, label: str, money: str, levels: Sequence[Mapping[str, Any]], list_tool: str,
                    inputs: Mapping[str, str], items: str, status: str, active: Sequence[str], id_key: str = "id",
                    name_key: str = "name", paging: Mapping[str, str] | None = None, color: str | None = None,
                    icon: str | None = None, empty_fields: str | None = "omitted",
                    created_key: str | None = None, defaults: Mapping[str, str] | None = None,
                    count_tool: str | None = None) -> dict[str, Any]:
    """The describe answer, checked: a level's parent must be a level above it, the inputs must name `account` and
    `level`, and money must say its unit. A mistake here fails the connector's own tests, not a person's QC run."""
    if not label.strip():
        raise ValueError("describe: label is required")
    if money not in MONEY:
        raise ValueError(f"describe: money is one of {MONEY}")
    out_levels: list[dict[str, Any]] = []
    keys: list[str] = []
    for lv in levels:
        key, parent = str(lv.get("key") or ""), lv.get("parent")
        if not key or not str(lv.get("label") or "").strip():
            raise ValueError("describe: every level has a key and a label")
        if key in keys:
            raise ValueError(f"describe: level {key} is listed twice")
        if parent is not None and parent not in keys:
            raise ValueError(f"describe: {key}'s parent {parent} must be a level listed above it")
        if parent is not None and not lv.get("parent_field"):
            raise ValueError(f"describe: {key} needs parent_field (the item key holding its {parent} id)")
        keys.append(key)
        out_levels.append({"key": key, "label": str(lv["label"]), "parent": parent,
                           **({"parent_field": str(lv["parent_field"])} if parent is not None else {})})
    if not out_levels or out_levels[0]["parent"] is not None:
        raise ValueError("describe: the first level is the top one (no parent)")
    unknown = set(inputs) - set(LIST_INPUTS)
    if unknown:
        raise ValueError(f"describe: list inputs are among {LIST_INPUTS} (not {sorted(unknown)})")
    if "account" not in inputs or "level" not in inputs:
        raise ValueError("describe: the listing tool must take the account and the level")
    if paging is not None and not (paging.get("cursor_out") and paging.get("cursor_in")):
        raise ValueError("describe: paging names cursor_out and cursor_in")
    if "cursor" in inputs and paging is None:
        raise ValueError("describe: a listing tool that takes a cursor needs paging")
    if empty_fields is not None and empty_fields not in EMPTY:
        raise ValueError(f"describe: empty_fields is one of {EMPTY} (or left out)")
    if any(not str(k).strip() or not str(v).strip() for k, v in (defaults or {}).items()):
        raise ValueError("describe: each default names a field and says what the platform does when it is left out")
    return {"label": label.strip(), "color": color, "icon": icon, "money": money, "empty_fields": empty_fields,
            **({"defaults": {str(k): str(v) for k, v in defaults.items()}} if defaults else {}),
            "paging": dict(paging) if paging else None, "levels": out_levels,
            "list": {"tool": list_tool, "inputs": dict(inputs), "items": items, "id": id_key, "name": name_key,
                     "status": status, "active": list(active),
                     **({"created": created_key} if created_key else {}),
                     **({"count": count_tool} if count_tool else {})}}


def register(connector: Any, answer: Mapping[str, Any]) -> None:
    """Add `describe` to a kit Connector as a read tool answering `answer` (built with describe_answer)."""
    fixed = dict(answer)

    @connector.tool()
    async def describe(ctx: Context) -> dict[str, Any]:
        """What this platform is for venxr: its name, levels (top first, with their parents), how money amounts
        are given, how its listing tool pages, and which tool lists its objects and how to call it."""
        return fixed
