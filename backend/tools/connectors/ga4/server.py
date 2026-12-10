"""Google Analytics 4 connector (MCP server). Read-only.

Tools:
- list_properties: every GA4 property the login can read (Admin API account summaries), with currency and time zone
- list_fields: the dimensions and metrics a property offers, custom ones included (Data API metadata)
- run_report: one report (Data API runReport): date range, dimensions, metrics, optional filter and order

The person's Google token arrives per request (X-Platform-Token). Properties the person didn't switch on for
venxr are refused (X-Allowed-Accounts).
"""
from __future__ import annotations

import asyncio
import os
import re
from typing import Any

from kit import ApiError, Connector, Context, ToolError, current

ADMIN = os.getenv("GA4_ADMIN_BASE", "https://analyticsadmin.googleapis.com").rstrip("/")
DATA = os.getenv("GA4_DATA_BASE", "https://analyticsdata.googleapis.com").rstrip("/")
PAGE = 10000                                  # runReport rows per page (the API allows up to 250k)
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_:]{0,99}$")
_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2}|today|yesterday|\d{1,4}daysAgo)$")
_OPS = {"=": "EXACT", "contains": "CONTAINS", "begins_with": "BEGINS_WITH", "ends_with": "ENDS_WITH",
        "regex": "FULL_REGEXP"}


def _pid(v: str) -> str:
    return str(v).strip().removeprefix("properties/")


c = Connector("ga4", "Google Analytics", account_key="property_id", normalize_account=_pid,
              instructions="Read-only access to Google Analytics 4 properties: list properties, their fields, and "
                           "reports (sessions, users, conversions, revenue by date, channel, campaign, page…).")


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {current().token}"}


@c.tool()
async def list_properties(ctx: Context) -> dict[str, Any]:
    """Every GA4 property this Google login can read: id, name, account, currency, time zone."""
    out: list[dict[str, Any]] = []
    token: str | None = None
    for _ in range(50):
        params: dict[str, Any] = {"pageSize": 200}
        if token:
            params["pageToken"] = token
        page = await c.json("GET", f"{ADMIN}/v1beta/accountSummaries", headers=_auth(), params=params)
        for acc in page.get("accountSummaries") or []:
            for p in acc.get("propertySummaries") or []:
                out.append({"id": _pid(p.get("property", "")), "name": p.get("displayName") or p.get("property"),
                            "account": str(acc.get("account", "")).removeprefix("accounts/"),
                            "account_name": acc.get("displayName") or "", "type": p.get("propertyType", "")})
        token = page.get("nextPageToken")
        if not token:
            break
    sem = asyncio.Semaphore(5)

    async def details(p: dict[str, Any]) -> None:
        async with sem:
            try:
                d = await c.json("GET", f"{ADMIN}/v1beta/properties/{p['id']}", headers=_auth())
            except ApiError:
                return                                   # listed but unreadable in detail: keep the summary
            p["currency"] = d.get("currencyCode")
            p["timezone"] = d.get("timeZone")
    await asyncio.gather(*(details(p) for p in out[:300]))
    out = c.only_allowed(out)
    return {"properties": out, "count": len(out)}


@c.tool()
async def list_fields(ctx: Context, property_id: str, search: str | None = None, limit: int = 200) -> dict[str, Any]:
    """The dimensions and metrics this property offers (custom ones included). `search` filters by name."""
    pid = c.allow(property_id)
    meta = await c.json("GET", f"{DATA}/v1beta/properties/{pid}/metadata", headers=_auth())
    word = (search or "").lower().strip()

    def keep(x: dict[str, Any]) -> bool:
        return not word or word in str(x.get("apiName", "")).lower() or word in str(x.get("uiName", "")).lower()
    dims = [{"name": d["apiName"], "label": d.get("uiName"), "category": d.get("category"),
             **({"custom": True} if d.get("customDefinition") else {})}
            for d in meta.get("dimensions") or [] if keep(d)]
    mets = [{"name": m["apiName"], "label": m.get("uiName"), "type": m.get("type"),
             **({"custom": True} if m.get("customDefinition") else {})}
            for m in meta.get("metrics") or [] if keep(m)]
    lim = max(1, min(int(limit or 200), 1000))
    return {"property_id": pid, "dimensions": dims[:lim], "metrics": mets[:lim],
            "more": max(0, len(dims) - lim) + max(0, len(mets) - lim)}


def _filter(flt: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """[{field, op, value}] -> a GA4 dimension filter (all must match)."""
    exprs = []
    for f in flt or []:
        name, op, value = str(f.get("field", "")), str(f.get("op", "=")), f.get("value")
        if not _NAME.match(name):
            raise ToolError(f"'{name}' isn't a valid GA4 field name.")
        if op == "in":
            vals = [str(v) for v in (value if isinstance(value, list) else [value])][:100]
            e = {"filter": {"fieldName": name, "inListFilter": {"values": vals}}}
        elif op in _OPS:
            e = {"filter": {"fieldName": name, "stringFilter": {"matchType": _OPS[op], "value": str(value),
                                                                "caseSensitive": False}}}
        else:
            raise ToolError(f"Filter op '{op}' isn't supported (use =, in, contains, begins_with, ends_with, regex).")
        if f.get("not"):
            e = {"notExpression": e}
        exprs.append(e)
    if not exprs:
        return None
    return exprs[0] if len(exprs) == 1 else {"andGroup": {"expressions": exprs}}


def _num(v: str | None, kind: str) -> Any:
    if v is None or v == "":
        return None
    try:
        f = float(v)
    except ValueError:
        return v
    return int(round(f)) if kind == "TYPE_INTEGER" else f


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, property_id: str, start_date: str, end_date: str, metrics: list[str],
                     dimensions: list[str] | None = None, dimension_filter: list[dict[str, Any]] | None = None,
                     order_by: str | None = None, descending: bool = True, limit: int = 10000,
                     deadline: float | None = None) -> dict[str, Any]:
    """A GA4 report for one property. Dates are YYYY-MM-DD (or today / yesterday / NdaysAgo). Up to 9 dimensions
    and 10 metrics. dimension_filter: [{field, op (=, in, contains, begins_with, ends_with, regex), value, not}].
    Rows carry property_id plus one key per dimension and metric. Totals over the whole range come back too."""
    pid = c.allow(property_id)
    dims = [str(d) for d in (dimensions or [])]
    mets = [str(m) for m in metrics or []]
    if not mets:
        raise ToolError("At least one metric is needed (e.g. sessions, totalUsers, conversions, totalRevenue).")
    if len(dims) > 9 or len(mets) > 10:
        raise ToolError("GA4 allows up to 9 dimensions and 10 metrics per report.")
    for n in dims + mets:
        if not _NAME.match(n):
            raise ToolError(f"'{n}' isn't a valid GA4 field name. list_fields shows what this property has.")
    for d in (start_date, end_date):
        if not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a date GA4 understands (YYYY-MM-DD, today, yesterday, NdaysAgo).")
    cap = max(1, min(int(limit or 10000), c.max_rows))
    body: dict[str, Any] = {"dateRanges": [{"startDate": start_date, "endDate": end_date}],
                            "dimensions": [{"name": d} for d in dims], "metrics": [{"name": m} for m in mets],
                            "limit": min(PAGE, cap), "metricAggregations": ["TOTAL"], "returnPropertyQuota": True}
    flt = _filter(dimension_filter)
    if flt:
        body["dimensionFilter"] = flt
    if order_by:
        if order_by in mets:
            body["orderBys"] = [{"metric": {"metricName": order_by}, "desc": bool(descending)}]
        elif order_by in dims:
            body["orderBys"] = [{"dimension": {"dimensionName": order_by}, "desc": bool(descending)}]
    rows: list[dict[str, Any]] = []
    totals: dict[str, Any] = {}
    meta: dict[str, Any] = {}
    total_rows = 0
    offset = 0
    while True:
        page = await c.json("POST", f"{DATA}/v1beta/properties/{pid}:runReport", headers=_auth(),
                            json={**body, "offset": offset})
        dh = [h["name"] for h in page.get("dimensionHeaders") or []]
        mh = [(h["name"], h.get("type", "")) for h in page.get("metricHeaders") or []]
        for r in page.get("rows") or []:
            row: dict[str, Any] = {"property_id": pid}
            for name, v in zip(dh, r.get("dimensionValues") or []):
                row[name] = v.get("value")
            for (name, kind), v in zip(mh, r.get("metricValues") or []):
                row[name] = _num(v.get("value"), kind)
            rows.append(row)
        if not totals and page.get("totals"):
            t = page["totals"][0]
            totals = {name: _num(v.get("value"), kind) for (name, kind), v in zip(mh, t.get("metricValues") or [])}
        meta = page.get("metadata") or meta
        total_rows = int(page.get("rowCount") or len(rows))
        offset += len(page.get("rows") or [])
        if not page.get("rows") or offset >= total_rows or len(rows) >= cap or current().left() < 15:
            break
    quota = (page.get("propertyQuota") or {}).get("tokensPerDay") or {}
    out = c.rows_out(rows[:cap], property_id=pid, currency=meta.get("currencyCode"), timezone=meta.get("timeZone"),
                     totals=totals, total_rows=total_rows)
    if total_rows > len(rows[:cap]):
        out["partial_note"] = f"{len(rows[:cap])} of {total_rows} rows returned; add a filter or fewer dimensions."
    if meta.get("subjectToThresholding"):
        out["thresholding_note"] = ("GA4 withheld some rows to protect user privacy (thresholding): small "
                                    "numbers may be missing, so totals can be higher than the rows add up to.")
    if meta.get("dataLossFromOtherRow"):
        out["other_row_note"] = "Some values were grouped into '(other)' because the data has too many distinct values."
    if quota.get("remaining") is not None and int(quota.get("remaining") or 0) < 2000:
        out["quota_note"] = f"This property has only {quota.get('remaining')} GA4 quota tokens left today."
    return out


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
