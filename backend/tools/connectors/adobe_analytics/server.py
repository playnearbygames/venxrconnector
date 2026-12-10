"""Adobe Analytics connector (MCP server): every Analytics 2.0 API operation.

An account here is one report suite of one Analytics company: "<globalCompanyId>:<rsid>". A person's Adobe login can
belong to several organisations and companies; each company's report suites are listed.

Tools:
- whoami: the Adobe user and the organisations and Analytics companies the login reaches (discovery/me)
- list_report_suites: every report suite of every company the login reaches, with currency and time zone
- get_report_suite / list_virtual_report_suites
- list_fields: a report suite's dimensions and metrics (custom eVars, props, events, calculated metrics included)
- list_segments / list_calculated_metrics / list_date_ranges / list_annotations / list_marketing_channels
- list_projects / get_project: Analysis Workspace projects (names, owners, what they hold)
- top_items: a dimension's top values (optionally matching words)
- run_report: metrics by up to five dimensions. Adobe ranks one dimension per request, so each further dimension is a
  breakdown of the rows above it (one request per row), capped by max_requests; segments, a search on any
  dimension's values, sorting, totals
- realtime_report: the last minutes or hours, minute by minute
- list_endpoints / adobe_query: every other read of Adobe's Analytics 2.0 APIs, from catalog.json (built from Adobe's
  own OpenAPI files): a dimension, metric, segment, calculated metric (and its functions), date range, annotation or
  project by id, users, component tags and shares, usage logs, report suites and their time zones, virtual report
  suites, classifications (datasets, jobs, exports), data feeds, Data Warehouse requests, Data Sources, cloud export
  locations, Data Repair jobs and estimates, the Livestream schema, component migration to Customer Journey
  Analytics, validating a segment, calculated metric, project or virtual report suite definition, raw /reports
- adobe_change: every write of those APIs (create, change, delete segments, calculated metrics, date ranges,
  annotations, projects, virtual report suites, tags and shares, classifications, data feeds, Data Warehouse
  requests, Data Sources uploads, cloud locations, Data Repair jobs, report suites, migration mappings). A write tool:
  it runs only on a change the person approved

Every request carries the person's Adobe token (X-Platform-Token), the API key of the venxr (or their own) Adobe project
(X-Api-Key) and the company (x-proxy-global-company-id). Adobe allows 12 requests every 6 seconds per user: requests
are paced to stay under it. Report suites the person didn't switch on are refused (X-Allowed-Accounts)."""
from __future__ import annotations

import asyncio
import collections
import hashlib
import json
import os
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

from kit import Connector, Context, ToolError, current

BASE = os.getenv("ADOBE_ANALYTICS_BASE", "https://analytics.adobe.io").rstrip("/")
DISCOVERY = os.getenv("ADOBE_DISCOVERY_URL", f"{BASE}/discovery/me")
RATE, WINDOW = int(os.getenv("ADOBE_RATE", "12")), float(os.getenv("ADOBE_RATE_WINDOW_S", "6"))
MARGIN_S = 0.3
MAX_DIMS = 5
DEFAULT_MAX_REQUESTS = 40
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ID = re.compile(r"^[A-Za-z0-9_./:-]{1,200}$")
_SAFE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")          # a company or report suite id, as it goes in a path
_SENT: dict[str, collections.deque] = {}          # per login: when its last requests went, for Adobe's rate limit
_LOCKS: dict[str, asyncio.Lock] = {}


def _acc(v: str) -> str:
    return str(v).strip()


c = Connector("adobe_analytics", "Adobe Analytics", normalize_account=_acc,
              instructions="Adobe Analytics (2.0 APIs): report suites, dimensions, metrics, segments, calculated "
                           "metrics, Workspace projects, ranked and broken-down reports, realtime, and every other read "
                           "(adobe_query); writes (adobe_change) on approved changes only.")


def _split(account_id: str) -> tuple[str, str]:
    aid = c.allow(account_id)
    company, _, rsid = aid.partition(":")
    if not company or not rsid or not _SAFE.match(company) or not _SAFE.match(rsid) or ".." in aid:
        raise ToolError(f"'{account_id}' isn't a report suite id (company:rsid, as list_report_suites gives it).")
    return company, rsid


def _company_of(account_id: str) -> str:
    return _split(account_id)[0]


def _headers(company: str | None = None) -> dict[str, str]:
    call = current()
    h = {"Authorization": f"Bearer {call.token}", "x-api-key": call.header("x-api-key"), "Accept": "application/json"}
    if not h["x-api-key"]:
        raise ToolError("Adobe Analytics needs the Adobe project's API key; connect it again on the venxr dashboard.")
    if company:
        h["x-proxy-global-company-id"] = company
    return h


async def _pace() -> None:
    """Hold a request until this login has sent fewer than RATE in the last WINDOW seconds (Adobe's limit per user)."""
    who = hashlib.sha256(current().token.encode()).hexdigest()[:16]
    now = time.monotonic()
    for k, q in list(_SENT.items()):         # forget logins with nothing in the window (tokens change every day)
        lk = _LOCKS.get(k)
        if k != who and (not q or now - q[-1] >= WINDOW) and not (lk and lk.locked()):
            _SENT.pop(k, None)
            _LOCKS.pop(k, None)
    lock = _LOCKS.setdefault(who, asyncio.Lock())
    async with lock:
        q = _SENT.setdefault(who, collections.deque())
        while True:
            now = time.monotonic()
            while q and now - q[0] >= WINDOW:
                q.popleft()
            if len(q) < RATE:
                q.append(now)
                return
            # a margin: Adobe counts a request when it arrives, a little after it is stamped here
            await asyncio.sleep(WINDOW - (now - q[0]) + MARGIN_S)


async def _get(path: str, company: str, params: dict[str, Any] | None = None) -> Any:
    await _pace()
    return await c.json("GET", f"{BASE}/api/{company}{path}", headers=_headers(company),
                        params={k: v for k, v in (params or {}).items() if v is not None})


async def _post(path: str, company: str, body: dict[str, Any]) -> Any:
    await _pace()
    return await c.json("POST", f"{BASE}/api/{company}{path}", headers=_headers(company), json=body)


def _content(r: Any) -> list[dict[str, Any]]:
    if isinstance(r, list):
        return r
    if isinstance(r, dict):
        return list(r.get("content") or r.get("rows") or [])
    return []


async def _pages(path: str, company: str, params: dict[str, Any], cap: int = 2000,
                 keep: Any = None) -> list[dict[str, Any]]:
    """Every page of a listing (Adobe pages with limit/page and says lastPage), up to `cap` items that `keep` accepts
    (all when no keep): a filter applied while paging, so items past the first page aren't cut off before it."""
    out: list[dict[str, Any]] = []
    page = 0
    while len(out) < cap:
        r = await _get(path, company, {**params, "limit": 1000 if keep else min(1000, cap), "page": page})
        items = _content(r)
        out += [x for x in items if keep(x)] if keep else items
        if not isinstance(r, dict) or r.get("lastPage", True) or not items:
            break
        page += 1
    return out[:cap]


async def _companies() -> list[dict[str, Any]]:
    await _pace()
    r = await c.json("GET", DISCOVERY, headers=_headers())
    out = []
    for org in r.get("imsOrgs") or []:
        for co in org.get("companies") or []:
            out.append({"company_id": co.get("globalCompanyId"), "company": co.get("companyName"),
                        "org_id": org.get("imsOrgId")})
    return [x for x in out if x["company_id"]]


@c.tool()
async def whoami(ctx: Context) -> dict[str, Any]:
    """The Adobe login: its organisations and the Analytics companies in them."""
    cos = await _companies()
    return {"companies": cos, "count": len(cos)}


def _suite(company: dict[str, Any] | str, s: dict[str, Any]) -> dict[str, Any]:
    cid = company["company_id"] if isinstance(company, dict) else company
    cname = company.get("company") if isinstance(company, dict) else None
    rsid = s.get("rsid") or s.get("id")
    return {"id": f"{cid}:{rsid}", "rsid": rsid, "name": s.get("name") or rsid, "company_id": cid,
            **({"company": cname} if cname else {}), "currency": s.get("currency"),
            "timezone": s.get("timezoneZoneinfo") or s.get("timezoneZoneInfo"),
            **({"virtual": True} if s.get("collectionItemType") == "virtualreportsuite" else {})}


@c.tool()
async def list_report_suites(ctx: Context) -> dict[str, Any]:
    """Every report suite the login can read, across its companies: id (company:rsid), name, company, currency,
    time zone."""
    out: list[dict[str, Any]] = []
    failed: list[str] = []
    for co in await _companies():
        try:
            suites = await _pages("/collections/suites", co["company_id"], {"expansion": "name,currency,timezoneZoneinfo"})
        except Exception as e:                       # one company the login can't read keeps the others listed
            failed.append(f"{co['company'] or co['company_id']}: {str(e)[:120]}")
            continue
        out += [_suite(co, s) for s in suites if s.get("rsid") or s.get("id")]
    out = c.only_allowed(out)
    res: dict[str, Any] = {"report_suites": out, "count": len(out)}
    if failed:
        res["note"] = "Some companies couldn't be listed: " + "; ".join(failed[:5])
    return res


@c.tool()
async def get_report_suite(ctx: Context, account_id: str) -> dict[str, Any]:
    """One report suite: name, currency, time zone, and its settings Adobe gives."""
    company, rsid = _split(account_id)
    s = await _get(f"/collections/suites/{rsid}", company, {"expansion": "name,currency,timezoneZoneinfo,parentRsid"})
    return {**_suite(company, s), "parent": s.get("parentRsid")}


@c.tool()
async def list_virtual_report_suites(ctx: Context, account_id: str) -> dict[str, Any]:
    """The virtual report suites built on this report suite (it seen through a segment)."""
    company, rsid = _split(account_id)
    items = [v for v in await _pages("/reportsuites/virtualreportsuites", company, {"expansion": "parentRsid,segmentList"})
             if v.get("parentRsid") == rsid]
    return {"virtual_report_suites": [{"id": f"{company}:{v.get('id')}", "rsid": v.get("id"), "name": v.get("name"),
                                       "parent": v.get("parentRsid"), "segments": v.get("segmentList")} for v in items],
            "count": len(items)}


def _short(i: str) -> str:
    return str(i).split("/", 1)[1] if "/" in str(i) else str(i)


@c.tool()
async def list_fields(ctx: Context, account_id: str, search: str | None = None, limit: int = 200) -> dict[str, Any]:
    """A report suite's dimensions and metrics, custom ones (eVars, props, events) and calculated metrics included.
    `search` narrows by words in the id or name. Use the `id` in reports (page, evar1, visits, cm123_abc...)."""
    company, rsid = _split(account_id)
    dims, mets, cms = await asyncio.gather(
        _get("/dimensions", company, {"rsid": rsid, "expansion": "categories,description"}),
        _get("/metrics", company, {"rsid": rsid, "expansion": "categories,description"}),
        _pages("/calculatedmetrics", company, {"rsids": rsid, "expansion": "definition"}, cap=500))
    word = (search or "").lower().strip()

    def keep(x: dict[str, Any]) -> bool:
        return not word or word in str(x.get("id", "")).lower() or word in str(x.get("title") or x.get("name") or "").lower()
    d = [{"id": _short(x["id"]), "name": x.get("title") or x.get("name"), "type": x.get("type"),
          "category": x.get("category"), **({"description": x["description"]} if x.get("description") else {})}
         for x in _content(dims) if x.get("id") and keep(x)]
    m = [{"id": _short(x["id"]), "name": x.get("title") or x.get("name"), "type": x.get("type"),
          "category": x.get("category")} for x in _content(mets) if x.get("id") and keep(x)]
    cm = [{"id": x["id"], "name": x.get("name"), "type": x.get("type"), "calculated": True}
          for x in cms if x.get("id") and keep(x)]
    lim = max(1, min(int(limit or 200), 2000))
    return {"account_id": f"{company}:{rsid}", "dimensions": d[:lim], "metrics": (m + cm)[:lim],
            "more": max(0, len(d) - lim) + max(0, len(m) + len(cm) - lim)}


@c.tool()
async def list_segments(ctx: Context, account_id: str, search: str | None = None, limit: int = 200) -> dict[str, Any]:
    """Segments that can be used on this report suite: id, name, owner, description."""
    company, rsid = _split(account_id)
    items = await _pages("/segments", company, {"rsids": rsid, "expansion": "description,ownerFullName,modified",
                                                "name": search or None}, cap=max(1, min(int(limit or 200), 2000)))
    return {"segments": [{"id": s.get("id"), "name": s.get("name"), "description": s.get("description"),
                          "owner": (s.get("owner") or {}).get("name") or s.get("ownerFullName"),
                          "modified": s.get("modified")} for s in items], "count": len(items)}


@c.tool()
async def list_calculated_metrics(ctx: Context, account_id: str, search: str | None = None,
                                  limit: int = 200) -> dict[str, Any]:
    """Calculated metrics for this report suite: id (use it in reports), name, type, description."""
    company, rsid = _split(account_id)
    items = await _pages("/calculatedmetrics", company, {"rsids": rsid, "expansion": "description,ownerFullName",
                                                         "name": search or None}, cap=max(1, min(int(limit or 200), 2000)))
    return {"calculated_metrics": [{"id": m.get("id"), "name": m.get("name"), "type": m.get("type"),
                                    "description": m.get("description")} for m in items], "count": len(items)}


@c.tool()
async def list_date_ranges(ctx: Context, account_id: str) -> dict[str, Any]:
    """The company's saved date ranges (name and definition)."""
    company = _company_of(account_id)
    items = await _pages("/dateranges", company, {"expansion": "definition"})
    return {"date_ranges": [{"id": d.get("id"), "name": d.get("name"), "definition": d.get("definition")}
                            for d in items], "count": len(items)}


@c.tool()
async def list_annotations(ctx: Context, account_id: str) -> dict[str, Any]:
    """Annotations people left on dates (a launch, an outage, a tracking change) for this report suite."""
    company, rsid = _split(account_id)
    items = await _pages("/annotations", company, {"expansion": "name,description,dateRange,color,applyToAllReports,reportSuiteName,rsid"})
    rows = [{"id": a.get("id"), "name": a.get("name"), "description": a.get("description"),
             "date_range": a.get("dateRange"), "all_suites": a.get("applyToAllReports")}
            for a in items if a.get("applyToAllReports") or a.get("rsid") in (None, rsid)]
    return {"annotations": rows, "count": len(rows)}


@c.tool()
async def list_marketing_channels(ctx: Context, account_id: str) -> dict[str, Any]:
    """The report suite's marketing channels (Paid Search, Email, Social...) as its admins set them up."""
    company, rsid = _split(account_id)
    # a POST that only reads: Adobe takes the report suites in the body (rsidList)
    r = await _post("/marketingchannels", company, {"rsidList": [rsid]})
    suites = r if isinstance(r, list) else _content(r)
    items = [m for x in suites if x.get("rsid") in (None, rsid) for m in x.get("marketingChannels") or []]
    return {"marketing_channels": [{"id": m.get("channelId"), "name": m.get("name"), "enabled": m.get("enabled"),
                                    "type": m.get("type")} for m in items], "count": len(items)}


@c.tool()
async def list_projects(ctx: Context, account_id: str, search: str | None = None, limit: int = 100) -> dict[str, Any]:
    """Analysis Workspace projects on this report suite the login can see: id, name, owner, last change."""
    company, rsid = _split(account_id)
    items = await _pages("/projects", company, {"expansion": "ownerFullName,modified,description"},
                         cap=max(1, min(int(limit or 100), 1000)), keep=lambda p: p.get("rsid") == rsid)
    word = (search or "").lower().strip()
    rows = [{"id": p.get("id"), "name": p.get("name"), "description": p.get("description"),
             "owner": (p.get("owner") or {}).get("name") or p.get("ownerFullName"), "modified": p.get("modified")}
            for p in items if not word or word in str(p.get("name", "")).lower()]
    return {"projects": rows, "count": len(rows)}


@c.tool()
async def get_project(ctx: Context, account_id: str, project_id: str) -> dict[str, Any]:
    """One Workspace project on this report suite: its panels and what each table and chart shows."""
    company, rsid = _split(account_id)
    pid = str(project_id)
    if not _ID.match(pid) or "/" in pid or ".." in pid:
        raise ToolError("That isn't a project id (list_projects gives them).")
    p = await _get(f"/projects/{quote(pid, safe='')}", company, {"expansion": "definition,ownerFullName,modified"})
    if not isinstance(p, dict):
        raise ToolError("Adobe Analytics didn't answer with a project.")
    if p.get("rsid") != rsid:               # a project on another suite (maybe one not switched on) isn't shown here
        raise ToolError(f"Project {project_id} isn't on this report suite; list_projects gives this suite's projects.")
    d = p.get("definition") or {}
    panels = []
    for pn in d.get("workspaces", [{}])[0].get("panels", []) if isinstance(d.get("workspaces"), list) else d.get("panels") or []:
        panels.append({"name": pn.get("name"), "date_range": (pn.get("dateRange") or {}).get("__entity__", {}).get("name")
                       if isinstance(pn.get("dateRange"), dict) else pn.get("dateRange"),
                       "visualizations": [{"type": v.get("type"), "name": v.get("name")} for v in pn.get("subPanels", [])]})
    return {"id": p.get("id"), "name": p.get("name"), "description": p.get("description"),
            "owner": (p.get("owner") or {}).get("name") or p.get("ownerFullName"), "modified": p.get("modified"),
            "rsid": p.get("rsid"), "panels": panels}


def _var(name: str) -> str:
    n = str(name).strip()
    if not _ID.match(n):
        raise ToolError(f"'{name}' isn't a dimension id (list_fields gives them).")
    return n if n.startswith("variables/") else f"variables/{n}"


def _met(name: str) -> str:
    n = str(name).strip()
    if not _ID.match(n):
        raise ToolError(f"'{name}' isn't a metric id (list_fields gives them).")
    if n.startswith(("metrics/", "cm")):
        return n
    return f"metrics/{n}"


def _range(start: str, end: str) -> str:
    for d in (start, end):
        if not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a date (YYYY-MM-DD).")
    a, b = date.fromisoformat(start), date.fromisoformat(end)
    if b < a:
        raise ToolError("end_date is before start_date.")
    return f"{a.isoformat()}T00:00:00.000/{(b + timedelta(days=1)).isoformat()}T00:00:00.000"     # the end is exclusive


_CLAUSE = {"contains": "CONTAINS", "=": "MATCH", "begins_with": "BEGINS-WITH", "ends_with": "ENDS-WITH"}


def _clause(filters: list[dict[str, Any]]) -> str:
    """[{op, value, not}] on one dimension -> Adobe's search clause: ( CONTAINS 'x' ) AND ( NOT MATCH 'y' )."""
    parts = []
    for f in filters:
        op = str(f.get("op") or "contains").lower()
        vals = f.get("value") if op == "in" else [f.get("value")]
        if op == "in":
            alts = " OR ".join(f"MATCH '{_q(v)}'" for v in vals or [])
            if not alts:
                raise ToolError("The 'in' filter needs at least one value.")
            parts.append(f"( {'NOT ' if f.get('not') else ''}( {alts} ) )")
            continue
        if op not in _CLAUSE:
            raise ToolError(f"Filter op '{op}' isn't supported (use =, in, contains, begins_with, ends_with, and not).")
        parts.append(f"( {'NOT ' if f.get('not') else ''}{_CLAUSE[op]} '{_q(vals[0])}' )")
    return " AND ".join(parts)


def _q(v: Any) -> str:
    return str(v if v is not None else "").replace("'", "\\'")


def _day(v: str) -> str:
    for fmt in ("%b %d, %Y", "%Y-%m-%d", "%B %d, %Y"):
        try:
            return datetime.strptime(str(v), fmt).date().isoformat()
        except ValueError:
            pass
    return str(v)


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, account_id: str, start_date: str, end_date: str, metrics: list[str],
                     dimensions: list[str] | None = None, segment_ids: list[str] | None = None,
                     filters: list[dict[str, Any]] | None = None, order_by: str | None = None,
                     descending: bool = True, limit: int = 50, max_requests: int = DEFAULT_MAX_REQUESTS,
                     include_nones: bool = False, limits: list[int] | None = None,
                     deadline: float | None = None) -> dict[str, Any]:
    """A report for one report suite. Dates YYYY-MM-DD. metrics: up to 10 ids (visits, pageviews, orders, revenue,
    event1, cm123_abc...). dimensions: up to 5 ids (daterangeday for by day, page, evar1, marketingchannel...); none:
    one total row. The first dimension is ranked; each further one is broken down under every row above it (one
    request per row, at most max_requests in all, default 40). limit: rows per dimension level (default 50, the first
    level up to 50,000); limits: rows for each level instead, one number per dimension (deeper levels up to 1,000).
    Days below the first level are always in date order. segment_ids: segments that apply to the whole report. filters: [{field (a dimension in the
    report), op (=, in, contains, begins_with, ends_with), value, not}] (a filter on another dimension needs a segment).
    order_by: a metric in the report (default the first), or the dimension itself (dates in order). Rows carry
    account_id, one key per dimension (and <dimension>_item_id), one per metric. `totals` are Adobe's totals for the
    whole range and segments."""
    company, rsid = _split(account_id)
    mets = [str(m) for m in metrics or [] if str(m).strip()]
    if not mets or len(mets) > 10:
        raise ToolError("Give 1 to 10 metrics (visits, pageviews, orders, revenue...; list_fields has them all).")
    dims = [str(d) for d in dimensions or [] if str(d).strip()]
    if len(dims) > MAX_DIMS:
        raise ToolError(f"Up to {MAX_DIMS} dimensions per report.")
    if len(set(dims)) != len(dims):
        raise ToolError("A dimension is listed twice.")
    api_m = [_met(m) for m in mets]
    names = [_short(m) for m in api_m]
    api_d = [_var(d) for d in dims]
    dnames = [_short(d) for d in api_d]
    dr = _range(start_date, end_date)
    by_dim: dict[str, list[dict[str, Any]]] = {}
    for f in filters or []:
        fld = _short(_var(str(f.get("field") or "")))
        if fld not in dnames:
            raise ToolError(f"A filter on {fld} needs {fld} in the report's dimensions (or a segment for it).")
        by_dim.setdefault(fld, []).append(f)
    sort_metric = 0
    sort_dim = False
    if order_by:
        ob = _short(str(order_by))
        if ob in names:
            sort_metric = names.index(ob)
        elif dnames and ob == dnames[0]:
            sort_dim = True
        else:
            raise ToolError(f"order_by must be one of the report's metrics ({', '.join(names)}) or its first dimension.")
    glob: list[dict[str, Any]] = [{"type": "dateRange", "dateRange": dr}]
    for s in segment_ids or []:
        if not _ID.match(str(s)):
            raise ToolError(f"'{s}' isn't a segment id (list_segments gives them).")
        glob.append({"type": "segment", "segmentId": str(s)})
    if limits is not None and (len(limits) != len(dims) or not all(str(n).isdigit() and int(n) >= 1 for n in limits)):
        raise ToolError("limits gives rows for each dimension level, one whole number per dimension.")
    per_level = [max(1, min(int(n), 50000 if i == 0 else 1000)) for i, n in enumerate(limits)] if limits is not None \
        else [max(1, min(int(limit or 50), 50000 if i == 0 else 200)) for i in range(max(1, len(dims)))]
    budget = {"left": max(1, min(int(max_requests or DEFAULT_MAX_REQUESTS), 500)), "cut": False}

    def by_date(level: int) -> bool:
        """Sorted by the dimension itself: the first level when order_by names it, and days below the first level
        (always in date order)."""
        return (sort_dim and level == 0) or (level > 0 and dnames[level] == "daterangeday")

    def body(level: int, parents: list[tuple[str, str]], page: int = 0) -> dict[str, Any]:
        mf = [{"id": str(i), "type": "breakdown", "dimension": d, "itemId": item} for i, (d, item) in enumerate(parents)]
        metrics_c = [{"columnId": str(j), "id": m, **({"filters": [x["id"] for x in mf]} if mf else {}),
                      **({"sort": "desc" if descending else "asc"} if j == sort_metric and not by_date(level) else {})}
                     for j, m in enumerate(api_m)]
        b: dict[str, Any] = {"rsid": rsid, "globalFilters": glob,
                             "metricContainer": {"metrics": metrics_c, **({"metricFilters": mf} if mf else {})},
                             "settings": {"limit": per_level[min(level, len(per_level) - 1)], "page": page,
                                          "countRepeatInstances": True,
                                          "nonesBehavior": "return-nones" if include_nones else "exclude-nones"}}
        if dims:
            b["dimension"] = api_d[level]
            if by_date(level):
                b["settings"]["dimensionSort"] = "asc" if not descending or dnames[level] == "daterangeday" else "desc"
            if dnames[level] in by_dim:
                b["search"] = {"clause": _clause(by_dim[dnames[level]])}
        return b

    async def ask(level: int, parents: list[tuple[str, str]]) -> dict[str, Any]:
        if budget["left"] <= 0 or current().left() < 12:
            budget["cut"] = True
            return {}
        budget["left"] -= 1
        return await _post("/reports", company, body(level, parents))

    def value(level: int, row: dict[str, Any]) -> Any:
        return _day(row.get("value")) if dnames[level] == "daterangeday" else row.get("value")

    rows: list[dict[str, Any]] = []
    first = await ask(0, [])
    totals = (first.get("summaryData") or {}).get("totals") or []
    out_totals = {n: totals[i] for i, n in enumerate(names) if i < len(totals)}
    if not dims:
        data = totals or ((first.get("rows") or [{}])[0].get("data") or [])
        rows.append({"account_id": f"{company}:{rsid}", **{n: (data[i] if i < len(data) else None) for i, n in enumerate(names)}})
    else:
        level_rows = [([], {}, r) for r in first.get("rows") or []]        # (parents, keys so far, row)
        for level in range(len(dims)):
            nxt: list[tuple[list[tuple[str, str]], dict[str, Any], dict[str, Any]]] = []
            for parents, keys, r in level_rows:
                k = {**keys, dnames[level]: value(level, r), f"{dnames[level]}_item_id": r.get("itemId")}
                if level == len(dims) - 1:
                    data = r.get("data") or []
                    rows.append({"account_id": f"{company}:{rsid}", **k,
                                 **{n: (data[i] if i < len(data) else None) for i, n in enumerate(names)}})
                else:
                    nxt.append((parents + [(api_d[level], str(r.get("itemId")))], k, r))
            if level == len(dims) - 1:
                break
            # breakdowns: one request per row above, a few at a time (paced to Adobe's limit)
            sem = asyncio.Semaphore(4)

            async def down(item):
                async with sem:
                    parents, k, _ = item
                    sub = await ask(level + 1, parents)
                    return [(parents, k, r) for r in sub.get("rows") or []]
            parts = await asyncio.gather(*(down(x) for x in nxt))
            level_rows = [x for p in parts for x in p]
    out = c.rows_out(rows, account_id=f"{company}:{rsid}", totals=out_totals,
                     requests=max(1, min(int(max_requests or DEFAULT_MAX_REQUESTS), 500)) - budget["left"])
    notes = []
    if budget["cut"]:
        notes.append(f"The breakdown stopped at {out['requests']} requests (max_requests) or to stay within time: rows "
                     "deeper down are missing for some items. Ask for fewer rows per level or fewer dimensions.")
    if dims and int(first.get("totalElements") or 0) > len(first.get("rows") or []):
        notes.append(f"{len(first.get('rows') or [])} of {first.get('totalElements')} {dnames[0]} values are shown "
                     "(raise limit for more).")
    if notes:
        out["notes"] = notes
    return out


@c.tool()
async def top_items(ctx: Context, account_id: str, dimension: str, start_date: str, end_date: str,
                    search: str | None = None, limit: int = 50) -> dict[str, Any]:
    """A dimension's top values in the period (by occurrences), optionally only those containing `search`: item id and
    value, e.g. to find the exact page or campaign name to filter on."""
    company, rsid = _split(account_id)
    dim = _var(dimension)
    r = await _get("/reports/topItems", company, {"rsid": rsid, "dimension": dim, "dateRange": _range(start_date, end_date),
                                                  "search-clause": f"( CONTAINS '{_q(search)}' )" if search else None,
                                                  "limit": max(1, min(int(limit or 50), 1000))})
    items = [{"item_id": x.get("itemId"), "value": x.get("value")} for x in _content(r)]
    return {"account_id": f"{company}:{rsid}", "dimension": _short(dim), "items": items, "count": len(items)}


@c.tool()
async def realtime_report(ctx: Context, account_id: str, metric: str = "pageviews", dimension: str | None = None,
                          minutes: int = 60, granularity: int = 1, limit: int = 10) -> dict[str, Any]:
    """The last minutes of one metric (up to 20 hours back, at most 60 periods), period by period (granularity 1, 5,
    10, 15 or 30 minutes), optionally split by one dimension's top values (limit per period). Needs real-time
    reporting set up for the report suite and a metric and dimension it collects in real time."""
    company, rsid = _split(account_id)
    m = int(minutes or 60)
    if not 1 <= m <= 1200:
        raise ToolError("minutes is 1 to 1200: Adobe keeps real-time data for the last 20 hours.")
    g = int(granularity or 1)
    if g not in (1, 5, 10, 15, 30):
        raise ToolError("granularity is 1, 5, 10, 15 or 30 minutes.")
    if -(-m // g) > 60:
        raise ToolError(f"{m} minutes at {g}-minute granularity is {-(-m // g)} periods; Adobe allows 60. Raise the "
                        "granularity or shorten the window.")
    b: dict[str, Any] = {"rsid": rsid, "globalFilters": [{"type": "dateRange", "dateRangeRelative": f"{m} minutes ago/now"}],
                         "metricContainer": {"metrics": [{"id": _met(metric), "columnId": "0"}]},
                         "dimensions": [{"id": "variables/daterangeminute", "dimensionColumnId": "0"}],
                         "settings": {"realTimeMinuteGranularity": g, "limit": max(1, min(int(limit or 10), 50))}}
    if dimension:
        b["dimensions"].append({"id": _var(dimension), "dimensionColumnId": "1"})
    r = await _post("/reports/realtime", company, b)
    rows = []
    for x in r.get("rows") or []:
        vals = x.get("values") or ([x["value"]] if x.get("value") is not None else [])
        d = x.get("data") or [None]
        rows.append({"minute": _minute(vals[0] if vals else None),
                     **({_short(dimension): vals[1] if len(vals) > 1 else None} if dimension else {}),
                     _short(_met(metric)): d[0]})
    tot = (r.get("summaryData") or {}).get("totals") or []
    return c.rows_out(rows, account_id=f"{company}:{rsid}", metric=_short(_met(metric)),
                      total=tot[0] if tot else None, timezone_note="Minutes are in the report suite's time zone.")


def _minute(label: Any) -> Any:
    """Adobe's real-time period label ("09:00 2026-11-24") as "2026-11-24 09:00"; anything else as it came."""
    mt = re.match(r"^(\d{1,2}:\d{2})\s+(\d{4}-\d{2}-\d{2})$", str(label or ""))
    return f"{mt.group(2)} {mt.group(1).zfill(5)}" if mt else label


# ----------------------------------------------------------------------------- every other operation, by catalog
CATALOG: dict[str, dict[str, Any]] = json.loads((Path(__file__).parent / "catalog.json").read_text())["endpoints"]
RSID_ARGS = ("rsid", "rsids", "rsidList", "reportSuiteId", "report_suite_id", "parentRsid", "toBeUsedInRsid",
             "curatedRsid", "copySettingsFromRsid")       # every argument or body field Adobe's files name a suite in
SUITE_KEYS = ("rsid", "parentRsid", "reportSuiteId", "curatedRsid")
TEXT_CAP = 200_000


def _summary(key: str, e: dict[str, Any], full: bool) -> dict[str, Any]:
    out: dict[str, Any] = {"endpoint": key, "about": e["about"] if full else e["about"].split(". ")[0][:140],
                           "area": e["area"], "required": sorted(k for k, v in e["params"].items() if v["required"])}
    if e.get("write"):
        out["write"] = True
    if e.get("deletes"):
        out["deletes"] = True
    if full:
        out["api"] = e["api"]
        out["params"] = {k: {x: v[x] for x in ("in", "required", "type", "about", "enum", "default") if x in v}
                         for k, v in e["params"].items()}
        if "body" in e:
            out["body"] = e["body"]
            out["body_type"] = e["body_type"]
            out["body_required"] = e.get("body_required", False)
        if e.get("returns"):
            out["returns"] = e["returns"]
        out["tool"] = "adobe_change" if e.get("write") else "adobe_query"
    return out


@c.tool()
async def list_endpoints(ctx: Context, area: str | None = None, endpoint: str | None = None,
                         search: str | None = None) -> dict[str, Any]:
    """Every Adobe Analytics 2.0 API operation, from Adobe's own API files. `endpoint` ("GET /segments/{id}"):
    everything about it: parameters (path, query), the JSON body's fields (* = required) and what it returns. `area`
    (segments, calculatedmetrics, dateranges, annotations, projects, reports, dimensions, metrics, users,
    componentmetadata, auditlogs, reportsuites, marketingchannels, classifications, data-feeds, data-warehouse,
    datasources, datarepair, cloud-locations, cja-migration, livestream) and/or words in `search`: a summary of each.
    Neither: the areas and their operations. Writes (write: true) go through adobe_change."""
    if endpoint:
        key = " ".join(str(endpoint).split())
        e = CATALOG.get(key)
        if e is None:
            raise ToolError(f"{endpoint} isn't an Adobe Analytics operation here (\"METHOD /path\" as list_endpoints "
                            "names it).")
        return _summary(key, e, True)
    word = (search or "").lower().strip()
    if not area and not word:
        groups: dict[str, list[str]] = {}
        for k, e in sorted(CATALOG.items()):
            groups.setdefault(e["area"], []).append(k)
        return {"areas": groups, "count": len(CATALOG),
                "next": "list_endpoints(endpoint='GET /segments/{id}') for one in full"}
    rows = [_summary(k, e, False) for k, e in sorted(CATALOG.items())
            if (not area or e["area"] == area) and (not word or word in k.lower() or word in e["about"].lower())]
    return {"endpoints": rows, "count": len(rows)}


def _suites_in(v: Any) -> list[str]:
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v).split(",") if x.strip()]


def _check_suites(company: str, values: list[str]) -> None:
    for r in values:
        c.allow(f"{company}:{r}")          # a report suite the person didn't switch on is refused


def _keep_suites(company: str, data: Any) -> Any:
    """Drop listed items that belong to a report suite the person didn't switch on (when the backend sent a list)."""
    allowed = current().allowed
    if allowed is None:
        return data

    def ok(x: Any) -> bool:
        return not isinstance(x, dict) or all(
            not x.get(k) or not isinstance(x.get(k), str) or c.norm(f"{company}:{x[k]}") in allowed for k in SUITE_KEYS)
    if isinstance(data, list):
        return [_keep_suites(company, x) for x in data if ok(x)]
    if isinstance(data, dict):
        if not ok(data):
            raise ToolError("That belongs to a report suite that isn't switched on for venxr.")
        return {k: _keep_suites(company, v) if isinstance(v, (list, dict)) else v for k, v in data.items()}
    return data


async def _call(account_id: str, endpoint: str, params: dict[str, Any] | None, body: Any, write: bool) -> dict[str, Any]:
    company, rsid = _split(account_id)
    key = " ".join(str(endpoint or "").split())
    e = CATALOG.get(key)
    if e is None:
        raise ToolError(f"{endpoint} isn't an Adobe Analytics operation here. list_endpoints lists them.")
    if write and not e.get("write"):
        raise ToolError(f"{key} only reads: use adobe_query.")
    if not write and e.get("write"):
        raise ToolError(f"{key} changes Adobe Analytics: it goes through adobe_change, on a change the person approves.")
    spec = e["params"]
    p = {k: v for k, v in (params or {}).items() if v is not None}
    unknown = sorted(set(p) - set(spec))
    if unknown:
        raise ToolError(f"{key} doesn't take {', '.join(unknown)}. Its parameters: {', '.join(sorted(spec)) or 'none'}"
                        + (" (and a body)" if "body" in e else "") + ".")
    for name in RSID_ARGS:                              # the report suite: this account's, unless another is named
        if name in spec and name not in p and spec[name]["required"]:
            p[name] = [rsid] if spec[name]["type"].startswith("array") else rsid
        if name in p:
            _check_suites(company, _suites_in(p[name]))
    if isinstance(body, dict):
        for name in RSID_ARGS:
            if name in body:
                _check_suites(company, _suites_in(body[name]))
    missing = sorted(k for k, v in spec.items() if v["required"] and p.get(k) in (None, ""))
    if missing:
        raise ToolError(f"{key} needs {', '.join(missing)}.")
    if e.get("body_required") and body in (None, "", {}):
        raise ToolError(f"{key} needs a body: {json.dumps(e.get('body'))[:300]}")
    if body is not None and "body" not in e:
        raise ToolError(f"{key} takes no body.")
    for k, v in p.items():
        allowed = [str(a) for a in spec[k].get("enum") or []]
        bad = [x for x in _suites_in(v) if allowed and x not in allowed]
        if bad:
            raise ToolError(f"{k} must be {'among' if spec[k]['type'].startswith('array') else 'one of'} "
                            f"{', '.join(allowed)} (got {', '.join(bad)}).")
    path = e["path"]
    for k, v in p.items():
        if spec[k]["in"] == "path":
            sv = str(v)
            if not _ID.match(sv) or "/" in sv or ".." in sv:
                raise ToolError(f"{k} '{sv}' isn't an id.")
            path = path.replace("{" + k + "}", quote(sv, safe=""))
    left = re.findall(r"{(\w+)}", path)
    if left:
        raise ToolError(f"{key} needs {', '.join(left)}.")
    query = {k: (",".join(map(str, v)) if isinstance(v, list) else str(v).lower() if isinstance(v, bool) else v)
             for k, v in p.items() if spec[k]["in"] == "query"}
    form = {k: v for k, v in p.items() if spec[k]["in"] in ("", "formData")}
    url = f"{BASE}/api/{company}{path}" if e.get("company_in_path", True) else f"{BASE}/api{path}"
    kw: dict[str, Any] = {"headers": _headers(company), "params": query or None}
    btype = e.get("body_type") or "application/json"
    if body is not None or form:
        if "multipart" in btype:
            content = body.get("file") if isinstance(body, dict) else body
            if not isinstance(content, str):
                raise ToolError(f"{key} uploads a file: give its content as body (text), or body {{\"file\": text}}.")
            kw["files"] = {"file": ("upload.csv" if "csv" in path else "upload.txt", content.encode())}
        elif "form-urlencoded" in btype:
            kw["data"] = {**form, **(body if isinstance(body, dict) else {})}
        else:
            kw["json"] = body
    await _pace()
    # a write is sent once: a retry after a server error could make the same segment or job twice
    r = await c.request(e["method"], url, retries=0 if write else 3, **kw)
    out: dict[str, Any] = {"endpoint": key}
    ctype = r.headers.get("content-type", "")
    if not r.content:
        out["ok"] = True
        return out
    if "json" not in ctype and (e.get("returns") or not r.text.lstrip().startswith(("{", "["))):
        out["text"] = r.text[:TEXT_CAP]
        if len(r.text) > TEXT_CAP:
            out["truncated_note"] = f"Only the first {TEXT_CAP:,} characters of {len(r.text):,} are returned."
        return out
    try:
        data = _keep_suites(company, r.json())
    except ValueError:
        raise ToolError("Adobe Analytics sent an answer that isn't JSON.") from None
    if isinstance(data, list):
        out.update(c.rows_out([x if isinstance(x, dict) else {"value": x} for x in data]))
    elif isinstance(data, dict) and isinstance(data.get("content"), list):
        out.update(c.rows_out([x if isinstance(x, dict) else {"value": x} for x in data["content"]]))
        out["page"] = {k: data[k] for k in ("number", "size", "totalElements", "totalPages", "lastPage", "firstPage")
                       if k in data}
    else:
        out["object"] = data
    return out


@c.tool(deadline_arg="deadline")
async def adobe_query(ctx: Context, account_id: str, endpoint: str, params: dict[str, Any] | None = None,
                      body: Any = None, deadline: float | None = None) -> dict[str, Any]:
    """One Adobe Analytics read that the other tools don't cover (list_endpoints names them): endpoint is "METHOD
    /path" ("GET /dimensions/{id}", "GET /users", "GET /classifications/datasets/{dataset_id}", "POST
    /segments/validate"...). params: its path and query parameters (the report suite fills rsid where one is needed);
    body: the JSON body of a POST that only reads or checks. Returns rows (a listing), object, or text (a CSV)."""
    return await _call(account_id, endpoint, params, body, write=False)


@c.write_tool(destructive=True)
async def adobe_change(ctx: Context, account_id: str, endpoint: str, params: dict[str, Any] | None = None,
                       body: Any = None) -> dict[str, Any]:
    """One Adobe Analytics write, on a change the person approved (list_endpoints names them, write: true):
    create, change or delete segments, calculated metrics, date ranges, annotations, projects, virtual report suites,
    component tags and shares; classifications, data feeds, Data Warehouse requests, Data Sources accounts and
    uploads, cloud export locations, Data Repair jobs, report suites, migration mappings. params: path and query
    parameters; body: the JSON body (list_endpoints shows its fields), or a file's text for an upload."""
    return await _call(account_id, endpoint, params, body, write=True)


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
