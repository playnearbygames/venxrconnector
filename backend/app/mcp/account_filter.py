"""Meta and Google Ads results show only the ad accounts the user enabled for AI access.

Ported from the Node gateway (main, "mcp updates": hideDisabledAccounts). The platforms in
backend/tools/connectors don't need this: their kit already drops other accounts from results
(X-Allowed-Accounts).

In any JSON array, an object is matched by the first of account_id / customer_id / id it has (a campaign
carries account_id, an account itself only id) and dropped when that ID is one of the user's connected
accounts that is not enabled. Objects keyed by account ID (bulk tools) lose those keys. IDs that aren't ad
accounts (pages, interests, campaigns of enabled accounts) are kept. Counters next to a filtered list are kept
in step, and a note says how many accounts were held back.
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.services.usage import normalise_account_id

_OWNER_KEYS = ("account_id", "customer_id", "id")
_COUNTERS = ("total_fetched", "count", "total")
_ACCOUNT_KEY = re.compile(r"^(act_)?\d{6,}$|^\d{3}-\d{3}-\d{4}$")  # a dict key that is an ad account ID


class _Filter:
    def __init__(self, hidden: set[str]) -> None:
        self.hidden = hidden
        self.removed: set[str] = set()

    def _is_hidden(self, value: Any) -> bool:
        key = normalise_account_id(value)
        if key and key in self.hidden:
            self.removed.add(key)
            return True
        return False

    def _owner_hidden(self, item: Any) -> bool:
        if not isinstance(item, dict):
            return False
        owner = next((item[k] for k in _OWNER_KEYS if item.get(k) not in (None, "")), None)
        return owner is not None and self._is_hidden(owner)

    def walk(self, node: Any) -> Any:
        if isinstance(node, list):
            return [self.walk(item) for item in node if not self._owner_hidden(item)]
        if not isinstance(node, dict):
            return node
        out = {k: self.walk(v) for k, v in node.items() if not (_ACCOUNT_KEY.match(k) and self._is_hidden(k))}
        for k, v in out.items():
            if isinstance(v, list) and len(v) != len(node[k]):  # a list here lost items: its counters follow
                for counter in _COUNTERS:
                    if type(out.get(counter)) is int:
                        out[counter] = len(v)
        return out


def hide_disabled_accounts(result: dict[str, Any], hidden: set[str], note: str) -> dict[str, Any]:
    """`result` (an MCP tool result) without the accounts in `hidden` (normalised IDs). `note` is added, with
    `{n}` replaced by how many were held back, when anything was removed."""
    if not hidden:
        return result
    f = _Filter(hidden)
    content = []
    for block in result.get("content") or []:
        if block.get("type") != "text":
            content.append(block)
            continue
        try:
            parsed = json.loads(block.get("text") or "")
        except ValueError:
            content.append(block)
            continue
        before = len(f.removed)
        filtered = f.walk(parsed)
        content.append(block if len(f.removed) == before else {**block, "text": json.dumps(filtered, indent=2)})
    if not f.removed:
        return result
    out = {**result, "content": [*content, {"type": "text", "text": note.format(n=len(f.removed))}]}
    out.pop("structuredContent", None)  # it would still list the hidden accounts
    return out
