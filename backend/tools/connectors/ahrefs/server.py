"""Ahrefs connector (MCP server): every operation of the Ahrefs API v3, and every read's API units capped before it is
sent.

Ahrefs is research on any domain or keyword (the person's sites and their competitors), plus the workspace's own
projects: one API key is one Ahrefs workspace, the only "account" here. catalog.json holds every operation (built from
Ahrefs' OpenAPI spec and per-tool reference specs; see its `source`):
  reads:  Site Explorer (ratings, metrics, backlinks, referring domains, anchors, organic and paid keywords, pages,
          competitors, crawled pages, AI citations, histories), Keywords Explorer, SERP Overview, Rank Tracker (overview,
          competitors, their pages and domains, SERPs), Batch Analysis, Competitive Analysis (content gap, link
          intersect), Content Helper, Site Audit (projects, issues, page explorer, page content), Brand Radar (AI
          answers, mentions, citations, impressions, share of voice, cited pages and domains), GSC Insights, Web
          Analytics, Bot Analytics, Social Media (channels, posts, metrics), Management lists, Public (crawler IPs,
          free domain rating, top domains) and the workspace's units;
  writes: Management (projects, their keywords, tags and competitors, keyword lists, Brand Radar reports and prompts)
          and Social Media posts.

Tools:
- list_accounts: the workspace the key belongs to, with its plan and API units left this month
- limits_and_usage: the workspace's and the key's unit limits, use and reset date (free)
- list_endpoints: the catalog: each operation's parameters (with their allowed values), columns and what a column costs
- ahrefs_query: one read, any parameters; columns and filters checked against the catalog, the cost worked out before
  the call and refused when it is above max_units (or above what the workspace has left), the units charged reported
- ahrefs_change: one write (create, change or delete a project, keyword, tag, competitor, keyword list, Brand Radar
  report or prompt, or a social post). A write tool: it runs only on a change the person approved.

Units: an Ahrefs request costs max(50, rows x the sum of its columns' costs) (a column costs 1, some 5, 10 or 15); a
few cost a fixed amount per request (Site Audit issues and page content 50, Content Helper topics 1,000 and 500 more to
score your page); free endpoints (and Brand Radar on custom prompts) cost nothing; a repeated request answered from
Ahrefs' cache costs nothing.

The key arrives per request (X-Platform-Token)."""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from kit import ApiError, Connector, Context, ToolError, current

BASE = os.getenv("AHREFS_API_URL", "https://api.ahrefs.com/v3").rstrip("/")
_DOC = json.loads((Path(__file__).parent / "catalog.json").read_text())
CATALOG: dict[str, dict[str, Any]] = _DOC["endpoints"]
ALIASES: dict[str, str] = _DOC.get("aliases") or {}     # old names Ahrefs renamed (best-by-external-links...)
BASE_COST = 50                                  # Ahrefs' minimum charge for a request that isn't free
DEFAULT_MAX_UNITS = int(os.getenv("AHREFS_DEFAULT_MAX_UNITS", "5000"))
HARD_MAX_UNITS = int(os.getenv("AHREFS_HARD_MAX_UNITS", "50000"))
CHECK_LEFT_ABOVE = 1000                          # above this estimate, see what the workspace has left first (free call)
LIST_PARAMS = ("select", "where", "order_by", "limit", "offset")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _wid(key: str) -> str:
    """The workspace's id here: stable for a key, never the key itself."""
    return "ahrefs-" + hashlib.sha256(key.encode()).hexdigest()[:12]


c = Connector("ahrefs", "Ahrefs", instructions="The Ahrefs API v3: every read (Site Explorer, Keywords Explorer, SERP "
              "Overview, Rank Tracker, Batch and Competitive Analysis, Content Helper, Site Audit, Brand Radar, GSC "
              "Insights, Web and Bot Analytics, Social Media, Management, Public) with its API units worked out and "
              "capped before it is sent, and the workspace's writes (projects, keywords, keyword lists, Brand Radar "
              "reports and prompts, social posts) on approved changes only.")


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {current().token}", "Accept": "application/json"}


def _own(account_id: str | None) -> str:
    """The only account is the key's workspace; any other id is refused."""
    wid = _wid(current().token)
    if account_id and str(account_id).strip() != wid:
        raise ToolError(f"{account_id} isn't this Ahrefs workspace ({wid}).")
    return c.allow(wid)


async def _usage() -> dict[str, Any]:
    r = await c.json("GET", f"{BASE}/subscription-info/limits-and-usage", headers=_auth())
    return r.get("limits_and_usage") or {}


def _left(u: dict[str, Any]) -> int | None:
    """Units this key can still spend this month: the tighter of the key's and the workspace's limit (None: no limit)."""
    lefts = []
    if u.get("units_limit_api_key") is not None:
        lefts.append(int(u["units_limit_api_key"]) - int(u.get("units_usage_api_key") or 0))
    if u.get("units_limit_workspace") is not None:
        lefts.append(int(u["units_limit_workspace"]) - int(u.get("units_usage_workspace") or 0))
    return max(0, min(lefts)) if lefts else None


@c.tool()
async def list_accounts(ctx: Context) -> dict[str, Any]:
    """The Ahrefs workspace this key belongs to (one key, one workspace): id, plan and the API units left this month."""
    u = await _usage()
    wid = _wid(current().token)
    acc = {"id": wid, "name": f"Ahrefs {u.get('subscription') or 'workspace'}".strip(),
           "subscription": u.get("subscription"), "units_left": _left(u), "usage_reset_date": u.get("usage_reset_date"),
           "key_expires": u.get("api_key_expiration_date")}
    rows = c.only_allowed([acc])
    return {"accounts": rows, "count": len(rows)}


async def _usage_out() -> dict[str, Any]:
    u = await _usage()
    return {"subscription": u.get("subscription"), "units_limit_api_key": u.get("units_limit_api_key"),
            "units_usage_api_key": u.get("units_usage_api_key"), "units_limit_workspace": u.get("units_limit_workspace"),
            "units_usage_workspace": u.get("units_usage_workspace"), "units_left": _left(u),
            "usage_reset_date": u.get("usage_reset_date"), "key_expires": u.get("api_key_expiration_date")}


@c.tool()
async def limits_and_usage(ctx: Context, account_id: str | None = None) -> dict[str, Any]:
    """The workspace's API units this month: the key's and the workspace's limits (None = no limit), what each has
    used, what is left, and when use resets. Costs no units."""
    _own(account_id)
    return await _usage_out()


SECTIONS = {"site-explorer": "a domain's or URL's ratings, metrics, backlinks, keywords, pages and competitors",
            "keywords-explorer": "keyword volumes, difficulty and ideas", "serp-overview": "a keyword's search results",
            "rank-tracker": "a Rank Tracker project's rankings, competitors and SERPs",
            "batch-analysis": "metrics for up to 100 targets at once",
            "competitive-analysis": "content gap and link intersect against competitors",
            "content-helper": "the topics the pages ranking for a keyword cover",
            "site-audit": "a Site Audit project's crawl: issues, pages, page content",
            "brand-radar": "the brand and competitors in AI answers: mentions, citations, impressions, share of voice",
            "gsc": "a project's Google Search Console data in Ahrefs", "web-analytics": "a project's Web Analytics",
            "bot-analytics": "bots crawling a project's site, from its logs",
            "social-media": "connected social channels, posts and their metrics",
            "management": "the workspace's projects, keywords, keyword lists, Brand Radar reports and prompts",
            "public": "Ahrefs' crawler IPs, free domain rating, top domains", "subscription-info": "the workspace's units"}


def _resolve(endpoint: str | None) -> str:
    path = str(endpoint or "").strip().strip("/")
    if path.startswith("v3/"):
        path = path[3:]
    return ALIASES.get(path, path)


def _cost_words(e: dict[str, Any]) -> str:
    if e.get("write") or e["free"]:
        return "free"
    cost = e.get("cost") or {}
    if "per_request" in cost:
        plus = ", ".join(f"+{v} with {k}" for k, v in (cost.get("plus") or {}).items())
        return f"{cost['per_request']} units a request" + (f" ({plus})" if plus else "")
    when = e.get("free_when")
    return "max(50, rows x the columns' units)" + (
        f"; free when {', '.join(f'{k}={v}' for k, v in when.items())}" if when else "")


def _summary(path: str, e: dict[str, Any], full: bool) -> dict[str, Any]:
    params = e["params"]
    out: dict[str, Any] = {"endpoint": path, "method": e["method"], "about": e["about"], "cost": _cost_words(e),
                           "required": sorted(k for k, v in params.items() if v["required"])}
    if e.get("write"):
        out["write"] = True
    if e.get("deprecated"):
        out["deprecated"] = True
    if full:
        out["params"] = {k: {x: v[x] for x in ("required", "type", "about", "enum", "format", "default") if x in v}
                         for k, v in params.items()}
        out["columns"] = {k: {"about": v["about"], "type": v["type"], "units": v.get("units", 1)}
                          for k, v in e["columns"].items()}
        if e.get("filters"):
            out["filters"] = e["filters"]
        if e.get("body"):
            out["body"] = e["body"]
        out["tool"] = "ahrefs_change" if e.get("write") else "ahrefs_query"
    else:                                    # the summary stays short: parameters and columns come with `endpoint`
        out["about"] = e["about"].split(". ")[0][:140]
        out["columns"] = len(e["columns"])
    return out


@c.tool()
async def list_endpoints(ctx: Context, account_id: str | None = None, section: str | None = None,
                         endpoint: str | None = None, search: str | None = None) -> dict[str, Any]:
    """Every Ahrefs API operation this connector can call. `endpoint` (e.g. site-explorer/organic-keywords): everything
    about it: each parameter (required, allowed values), each column with what it means and costs, the filter fields.
    `section` (site-explorer, keywords-explorer, serp-overview, rank-tracker, batch-analysis, competitive-analysis,
    content-helper, site-audit, brand-radar, gsc, web-analytics, bot-analytics, social-media, management, public) and/or
    words in `search`: a summary of each matching operation. Neither: the sections and their operations' names.
    Writes (write: true) go through ahrefs_change; a name ending #POST / #PATCH / #PUT / #DELETE is that method of a
    path that has another (brand-radar/cited-pages#POST takes its filters as a JSON body)."""
    _own(account_id)
    if endpoint:
        path = _resolve(endpoint)
        e = CATALOG.get(path)
        if e is None:
            raise ToolError(f"{endpoint} isn't an Ahrefs endpoint here. list_endpoints without `endpoint` lists them.")
        return _summary(path, e, True)
    word = (search or "").lower().strip()
    if not section and not word:
        groups: dict[str, list[str]] = {}
        for p in sorted(CATALOG):
            groups.setdefault(p.split("/")[0], []).append(p.split("/", 1)[1])
        return {"sections": {k: {"about": SECTIONS.get(k, ""), "endpoints": v} for k, v in groups.items()},
                "count": len(CATALOG),
                "next": "list_endpoints(section=...) for a section's summaries, (endpoint=...) for one in full"}
    if section and section not in {p.split("/")[0] for p in CATALOG}:
        raise ToolError(f"There's no section {section}. Sections: {', '.join(sorted(SECTIONS))}.")
    rows = [_summary(p, e, False) for p, e in sorted(CATALOG.items())
            if (not section or p.split("/")[0] == section) and (not word or word in p or word in e["about"].lower())]
    return {"endpoints": rows, "count": len(rows),
            "units": f"a call costs max({BASE_COST}, rows x the sum of its columns' costs) unless said otherwise"}


def _fields_of(where: Any) -> set[str]:
    """Every field a where-filter names (Ahrefs' boolean filter grammar)."""
    out: set[str] = set()
    if isinstance(where, dict):
        if isinstance(where.get("field"), str):
            out.add(where["field"])
        for k in ("and", "or"):
            for x in where.get(k) or []:
                out |= _fields_of(x)
        if "not" in where:
            out |= _fields_of(where["not"])
    return out


def _free_now(e: dict[str, Any], p: dict[str, Any]) -> bool:
    when = e.get("free_when") or {}
    return bool(e["free"] or (when and all(str(p.get(k)) == str(v) for k, v in when.items())))


def estimate(path: str, select: list[str], where: Any, order_by: str | None, rows: int,
             p: dict[str, Any] | None = None) -> int:
    """Units this request can cost at most: max(50, rows x the sum of the costs of its unique columns), or the
    endpoint's fixed charge per request."""
    e = CATALOG[path]
    if _free_now(e, p or {}):
        return 0
    cost = e.get("cost") or {}
    if "per_request" in cost:
        return int(cost["per_request"]) + sum(int(v) for k, v in (cost.get("plus") or {}).items() if (p or {}).get(k))
    cols = set(select) | _fields_of(where) | {x.split(":")[0] for x in (order_by or "").split(",") if x.strip()}
    if not select and "select" not in e["params"]:
        cols |= set(e["columns"])               # fixed fields: every column comes back, and is charged
    per_row = sum(int(e["columns"].get(col, {}).get("units", 1)) for col in cols) if cols else 1
    return max(BASE_COST, per_row * max(1, rows))


COUNTRIES = 250                                  # rows a by-country endpoint can return


def rows_guess(path: str, p: dict[str, Any]) -> int:
    """The most rows an endpoint without a `limit` can answer, for the cost estimate: a history has one row per day,
    week or month of its range, a SERP its top positions, a by-country table one row per country."""
    tail = path.split("/")[-1]
    if "date_from" in CATALOG[path]["params"]:
        try:
            a = datetime.fromisoformat(str(p.get("date_from"))).date()
            b = datetime.fromisoformat(str(p.get("date_to"))).date() if p.get("date_to") else datetime.now(timezone.utc).date()
        except ValueError:
            return 1
        days = max(1, (b - a).days + 1)
        grouping = str(p.get("history_grouping") or "monthly")
        return days if grouping == "daily" else -(-days // 7) if grouping == "weekly" else -(-days // 30)
    if tail == "serp-overview":
        return int(p.get("top_positions") or 100)
    if "country" in tail:
        return COUNTRIES
    if path.startswith("brand-radar/") and tail.endswith("-overview"):
        # a row per brand: the brand and its competitors (a report's are unknown here: up to 25)
        brands = [x for k in ("brand", "brands", "competitors") for x in (
            p[k] if isinstance(p.get(k), list) else str(p.get(k) or "").split(",")) if x]
        return len(brands) if brands and "report_id" not in p else 25
    return 1


def _rows(body: Any, e: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """An Ahrefs answer as rows: the list it holds (keywords, pages, backlinks...), or one object (metrics, rating)."""
    if isinstance(body, dict):
        lk = e.get("list_key")
        if lk and isinstance(body.get(lk), list):
            return [x for x in body[lk] if isinstance(x, dict)], None
        for v in body.values():
            if isinstance(v, list) and (not v or isinstance(v[0], dict)):
                return v, None
        for v in body.values():
            if isinstance(v, dict):
                return [v], v
        return [body], body
    if isinstance(body, list):
        return [x for x in body if isinstance(x, dict)], None
    return [], None


def _is_list(spec: dict[str, Any]) -> bool:
    return str(spec.get("type", "")).startswith("array")


def _check_values(path: str, spec: dict[str, dict[str, Any]], p: dict[str, Any]) -> None:
    unknown = sorted(set(p) - set(spec))
    if unknown:
        raise ToolError(f"{path} doesn't take {', '.join(unknown)}. Its parameters: {', '.join(sorted(spec)) or 'none'}.")
    missing = sorted(k for k, v in spec.items() if v["required"] and p.get(k) in (None, "", []))
    if missing:
        raise ToolError(f"{path} needs {', '.join(missing)}.")
    for k, v in p.items():
        allowed = [str(a) for a in (spec[k].get("enum") or [])]
        if not allowed:
            continue
        vals = v if isinstance(v, list) else str(v).split(",") if _is_list(spec[k]) else [v]
        bad = [str(x).strip() for x in vals if str(x).strip() not in allowed]
        if bad:
            raise ToolError(f"{k} must be {'among' if _is_list(spec[k]) else 'one of'} {', '.join(allowed)} "
                            f"(got {', '.join(bad)}).")


def _send_shape(e: dict[str, Any], p: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """(query, JSON body) for an operation: a GET sends everything in the query (lists comma-separated, objects as
    JSON); any other method sends its body parameters as JSON and the rest in the query."""
    spec = e["params"]
    query: dict[str, Any] = {}
    body: dict[str, Any] = {}
    for k, v in p.items():
        if e["method"] != "GET" and spec.get(k, {}).get("in", "body") == "body":
            if k == "select" and isinstance(v, str):            # a JSON body takes the columns as an array
                v = [x for x in v.split(",") if x]
            body[k] = v
        elif isinstance(v, list) and all(not isinstance(x, (dict, list)) for x in v):
            query[k] = ",".join(map(str, v))
        elif isinstance(v, (list, dict)):
            query[k] = json.dumps(v, separators=(",", ":"))
        elif isinstance(v, bool):
            query[k] = "true" if v else "false"
        else:
            query[k] = v
    return query, (body if e["method"] != "GET" else None)


async def _send(path: str, e: dict[str, Any], p: dict[str, Any]):
    query, body = _send_shape(e, p)
    url = f"{BASE}/{e.get('path') or path.split('#')[0]}"
    if body is None:
        return await c.request("GET", url, headers=_auth(), params=query)
    # a write is sent once: a retry after a server error could create the same project or post twice
    return await c.request(e["method"], url, headers=_auth(), params=query or None, json=body,
                           retries=0 if e.get("write") else 3)


@c.tool(deadline_arg="deadline")
async def ahrefs_query(ctx: Context, endpoint: str, account_id: str | None = None, params: dict[str, Any] | None = None,
                       select: list[str] | str | None = None, where: dict[str, Any] | str | None = None,
                       order_by: str | None = None, limit: int | None = None, offset: int | None = None,
                       start_date: str | None = None, end_date: str | None = None, max_units: int | None = None,
                       deadline: float | None = None) -> dict[str, Any]:
    """One Ahrefs API v3 read (list_endpoints names them and their parameters). params: the endpoint's own parameters
    (target, mode, country, keywords, project_id, report_id, data_source, targets...). select: the columns (list
    endpoints; default: a few cheap ones). where: Ahrefs' filter ({"and": [{"field": "volume", "is": ["gte", 1000]}]}).
    order_by: "column:desc". limit: rows (default 100). offset: where an endpoint pages by it. start_date / end_date
    (YYYY-MM-DD) fill the endpoint's date_from / date_to (or from / to), and `date` from end_date (default today).
    max_units: the most this call may spend (default 5,000): a call that could cost more is refused before it is sent.
    Returns rows (or `object` for one-object endpoints) and `units` (estimated, charged, from cache)."""
    _own(account_id)
    path = _resolve(endpoint)
    e = CATALOG.get(path)
    if e is None:
        raise ToolError(f"{endpoint} isn't an Ahrefs endpoint here. list_endpoints lists them.")
    if e.get("write"):
        raise ToolError(f"{path} changes the workspace: it goes through ahrefs_change, on a change the person approves.")
    if path == "subscription-info/limits-and-usage":
        return {"object": await _usage_out(), "units": {"estimated": 0, "charged": 0}}
    spec = e["params"]
    p: dict[str, Any] = {k: v for k, v in (params or {}).items() if v is not None}
    # select / where / order_by / limit / offset given inside params are moved to their own arguments, so they are
    # checked and counted in the estimate like any other (never sent unchecked)
    given = {"select": select, "where": where, "order_by": order_by, "limit": limit, "offset": offset}
    for k in LIST_PARAMS:
        if k in p:
            if given[k] is not None:
                raise ToolError(f"{k} is given twice (in params and on its own): give it once.")
            given[k] = p.pop(k)
    select, where, order_by, limit, offset = (given[k] for k in ("select", "where", "order_by", "limit", "offset"))
    unknown = sorted(set(p) - set(spec))
    if unknown:
        raise ToolError(f"{path} doesn't take {', '.join(unknown)}. Its parameters: {', '.join(sorted(spec))}.")
    # dates from the period
    for d in (start_date, end_date):
        if d and not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a date (YYYY-MM-DD).")
    if "date_from" in spec and "date_from" not in p and start_date:
        p["date_from"] = start_date
    if "date_to" in spec and "date_to" not in p and end_date:
        p["date_to"] = end_date
    if "from" in spec and "from" not in p and start_date:           # Web and Bot Analytics: date-times
        p["from"] = f"{start_date}T00:00:00Z"
    if "to" in spec and "to" not in p and end_date:
        p["to"] = f"{end_date}T23:59:59Z"
    if "date" in spec and "date" not in p and (spec["date"]["required"] or end_date):
        p["date"] = end_date or datetime.now(timezone.utc).date().isoformat()
    # columns
    cols: list[str] = []
    if "select" in spec:
        if isinstance(select, str):
            cols = [x.strip() for x in select.split(",") if x.strip()]
        else:
            cols = [str(x).strip() for x in (select or []) if str(x).strip()]
        known = e["columns"]
        if not cols:
            cols = [k for k, v in known.items() if v.get("units", 1) == 1][:6] or list(known)[:6]
        bad = [x for x in cols if known and x not in known]
        if bad:
            raise ToolError(f"{path} has no column {', '.join(bad)}. list_endpoints(endpoint='{path}') lists its columns.")
        p["select"] = ",".join(dict.fromkeys(cols))
    elif select:
        raise ToolError(f"{path} returns fixed fields: leave select out.")
    if where is not None:
        if "where" not in spec:
            raise ToolError(f"{path} takes no where filter.")
        w = where
        if isinstance(w, str):
            try:
                w = json.loads(w)
            except ValueError:
                raise ToolError("where must be Ahrefs' filter as JSON, e.g. {\"field\": \"volume\", \"is\": [\"gte\", 100]}.") from None
        known_f = set(e.get("filters") or []) | set(e["columns"]) if e.get("filters") else set()
        unknown_f = sorted(_fields_of(w) - known_f) if known_f else []
        if unknown_f:
            raise ToolError(f"The filter names {', '.join(unknown_f)}, which {path} doesn't have.")
        p["where"] = w if e["method"] != "GET" and spec["where"].get("in") == "body" else json.dumps(w, separators=(",", ":"))
        where = w
    if order_by:
        if "order_by" not in spec:
            raise ToolError(f"{path} can't be sorted.")
        names = {x.split(":")[0].strip() for x in str(order_by).split(",") if x.strip()}
        bad = sorted(names - set(e["columns"]) - set(e.get("filters") or [])) if e["columns"] else []
        if bad:
            raise ToolError(f"{path} can't be sorted by {', '.join(bad)}: it has no such column.")
        p["order_by"] = order_by
    rows_wanted = 1
    if "limit" in spec:
        rows_wanted = max(1, min(int(limit or 100), 100000))
        p["limit"] = rows_wanted
    elif path == "batch-analysis/batch-analysis":
        rows_wanted = len(p.get("targets") or [])
    else:
        rows_wanted = rows_guess(path, p)
    if offset:
        if "offset" not in spec:
            raise ToolError(f"{path} doesn't page by offset: narrow it with where or order_by instead.")
        p["offset"] = int(offset)
    if path == "batch-analysis/batch-analysis":
        if not isinstance(p.get("targets"), list) or not 1 <= len(p["targets"]) <= 100:
            raise ToolError("targets: 1 to 100 of {url, mode, protocol} (Ahrefs analyses up to 100 at a time).")
    _check_values(path, spec, p)
    # units: refused before the call when it could cost more than allowed
    cap = max(0, min(int(max_units if max_units is not None else DEFAULT_MAX_UNITS), HARD_MAX_UNITS))
    est = estimate(path, cols, where, order_by, rows_wanted, p)
    if est > cap:
        raise ToolError(f"This could cost up to {est:,} Ahrefs units, above the {cap:,} allowed for one call. Ask for "
                        "fewer rows or columns, or raise max_units if the person agrees to spend that much.")
    left = None
    if est > CHECK_LEFT_ABOVE:
        left = _left(await _usage())
        if left is not None and est > left:
            raise ToolError(f"This could cost up to {est:,} units and the workspace has {left:,} left this month.")
    r = await _send(path, e, p)
    try:
        data = r.json() if r.content else {}
    except ValueError:
        raise ApiError("the API sent an answer that isn't JSON", r.status_code) from None
    rows, obj = _rows(data, e)
    h = r.headers
    units = {"estimated": est,
             "charged": int(h.get("x-api-units-cost-total-actual") or h.get("x-api-units-cost-total") or 0),
             "per_row": int(h["x-api-units-cost-row"]) if h.get("x-api-units-cost-row", "").isdigit() else None,
             "from_cache": h.get("x-api-cache") == "hit"}
    if left is not None:
        units["left_before"] = left
    out = c.rows_out(rows, endpoint=path, units=units)
    if obj is not None:
        out["object"] = obj
    if "limit" in spec and len(rows) >= rows_wanted:
        out["more_note"] = (f"{rows_wanted} rows returned; there may be more (offset={int(offset or 0) + rows_wanted})."
                            if "offset" in spec else
                            f"{rows_wanted} rows returned; there may be more: raise limit, or narrow with where.")
    out["notes"] = [("Answered from Ahrefs' cache: no units spent." if units["from_cache"] else
                     f"This call cost {units['charged']:,} Ahrefs units (estimated up to {est:,}).")
                    + (f" The workspace had {left:,} left before it." if left is not None else "")] \
        + ([out["more_note"]] if out.get("more_note") else [])
    return out


@c.write_tool(destructive=True)
async def ahrefs_change(ctx: Context, endpoint: str, account_id: str | None = None,
                        params: dict[str, Any] | None = None) -> dict[str, Any]:
    """One Ahrefs write, on a change the person approved: list_endpoints names them (write: true) with their
    parameters. Management: create, rename, move or delete projects (management/projects#POST, update-project,
    projects#DELETE); add or delete a project's keywords, their tags and competitors; create, change or delete keyword
    lists; create or change Brand Radar reports, add, change or delete their prompts. Social Media: create, change or
    delete a post (social-media/post#POST, #PATCH, #DELETE). Writes cost no units. Returns Ahrefs' answer."""
    _own(account_id)
    path = _resolve(endpoint)
    e = CATALOG.get(path)
    if e is None:
        raise ToolError(f"{endpoint} isn't an Ahrefs endpoint here. list_endpoints lists them.")
    if not e.get("write"):
        raise ToolError(f"{path} only reads: use ahrefs_query.")
    p = {k: v for k, v in (params or {}).items() if v is not None}
    _check_values(path, e["params"], p)
    if path == "social-media/post#POST" and p.get("timing") == "scheduled" and not p.get("scheduled_at"):
        raise ToolError("A scheduled post needs scheduled_at.")
    r = await _send(path, e, p)
    try:
        data = r.json() if r.content else {}
    except ValueError:
        data = {"answer": r.text[:500]}
    return {"endpoint": path, "method": e["method"], "ok": True, "result": data}


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
