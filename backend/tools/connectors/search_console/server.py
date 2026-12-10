"""Google Search Console connector (MCP server): every method of the Search Console API.

Tools (Search Console API, searchconsole.googleapis.com):
- list_sites: every Search Console property the login can see (sites.list), with its permission level
- get_site: one property (sites.get)
- list_fields: the dimensions, metrics, search types and filter operators a search report takes
- run_report: organic search performance (searchanalytics.query): clicks, impressions, CTR and average position by
  date, hour, query, page, country, device, search appearance or branded/non-branded, for web, image, video, news,
  Discover or Google News; every page of rows, and the property's true totals (the rows leave out anonymised queries)
- inspect_url: how Google sees one URL (urlInspection.index.inspect): indexed or not and why, canonical, last crawl,
  robots.txt, sitemaps that list it, mobile usability, rich results, AMP
- list_sitemaps / get_sitemap: submitted sitemaps, their errors, warnings and URL counts (sitemaps.list / get)
- search_console_change: add or remove a property, submit or delete a sitemap (sites.add / delete, sitemaps.submit /
  delete). A write tool: it runs only on a change the person approved, and needs a Google login with Search Console
  write access (the webmasters scope; venxr's sign-in asks for webmasters.readonly today)

Not offered: the Mobile-Friendly Test (urlTestingTools.mobileFriendlyTest.run): Google retired it on 1 December 2023
and it no longer answers; inspect_url covers how Google sees a page.

The person's Google token arrives per request (X-Platform-Token). Properties they didn't switch on for venxr are
refused (X-Allowed-Accounts). A property is named by its siteUrl: "sc-domain:example.com" (a domain property) or
"https://www.example.com/" (a URL-prefix property)."""
from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import quote

from kit import Connector, Context, ToolError, current

BASE = os.getenv("SEARCH_CONSOLE_BASE", "https://searchconsole.googleapis.com").rstrip("/")
PAGE = int(os.getenv("SEARCH_CONSOLE_PAGE_SIZE", "25000"))        # the API's maximum rows per request
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# our names -> the API's
DIMENSIONS = {"date": "DATE", "hour": "HOUR", "query": "QUERY", "page": "PAGE", "country": "COUNTRY",
              "device": "DEVICE", "search_appearance": "SEARCH_APPEARANCE", "branded": "BRANDED_CLASSIFICATION"}
FILTERABLE = {"query", "page", "country", "device", "search_appearance", "branded"}
SEARCH_TYPES = {"web": "WEB", "image": "IMAGE", "video": "VIDEO", "news": "NEWS", "discover": "DISCOVER",
                "google_news": "GOOGLE_NEWS", "web_multimodal": "WEB_MULTIMODAL"}
AGGREGATION = {"auto": "AUTO", "by_property": "BY_PROPERTY", "by_page": "BY_PAGE",
               "by_news_showcase_panel": "BY_NEWS_SHOWCASE_PANEL"}
DATA_STATES = {"final": "FINAL", "all": "ALL", "hourly_all": "HOURLY_ALL"}
OPS = {"=": "EQUALS", "!=": "NOT_EQUALS", "contains": "CONTAINS", "not_contains": "NOT_CONTAINS",
       "regex": "INCLUDING_REGEX", "not_regex": "EXCLUDING_REGEX"}
METRICS = {"clicks": "clicks from Google Search results", "impressions": "times a result was shown",
           "ctr": "clicks / impressions, in % (Google gives 0-1)", "position": "average position of the topmost result (1 is the top)"}
# Discover and Google News have no position, and no query dimension
NO_QUERY = {"discover", "google_news"}


def _site(v: str) -> str:
    return str(v).strip()


c = Connector("search_console", "Google Search Console", account_key="site_url", normalize_account=_site,
              instructions="Google Search Console: properties, organic search performance (clicks, impressions, "
                           "CTR, position by query, page, country, device, date), URL inspection and sitemaps; adding "
                           "or removing properties and sitemaps on approved changes only.")


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {current().token}"}


def _enc(site: str) -> str:
    return quote(site, safe="")


def _kind(site: str) -> str:
    return "domain" if site.startswith("sc-domain:") else "url_prefix"


def _name(site: str) -> str:
    return site.removeprefix("sc-domain:") if site.startswith("sc-domain:") else site


@c.tool()
async def list_sites(ctx: Context) -> dict[str, Any]:
    """Every Search Console property this Google login can see: id (its siteUrl), name, kind (domain or url_prefix)
    and permission (owner, full, restricted). Properties the login isn't verified for have no data and are left out."""
    page = await c.json("GET", f"{BASE}/webmasters/v3/sites", headers=_auth())
    out, unverified = [], 0
    for s in page.get("siteEntry") or []:
        site = str(s.get("siteUrl") or "")
        level = str(s.get("permissionLevel") or "")
        if not site:
            continue
        if level == "SITE_UNVERIFIED_USER":
            unverified += 1
            continue
        out.append({"id": site, "name": _name(site), "kind": _kind(site),
                    "permission": level.removeprefix("SITE_").removesuffix("_USER").lower()})
    out.sort(key=lambda x: x["name"])
    out = c.only_allowed(out)
    res: dict[str, Any] = {"sites": out, "count": len(out)}
    if unverified:
        res["note"] = (f"{unverified} propert{'y' if unverified == 1 else 'ies'} this login isn't verified for "
                       "were left out (Search Console shows no data for them).")
    return res


@c.tool()
async def get_site(ctx: Context, site_url: str) -> dict[str, Any]:
    """One property: its siteUrl, kind and this login's permission on it."""
    site = c.allow(site_url)
    s = await c.json("GET", f"{BASE}/webmasters/v3/sites/{_enc(site)}", headers=_auth())
    level = str(s.get("permissionLevel") or "")
    return {"site_url": site, "name": _name(site), "kind": _kind(site),
            "permission": level.removeprefix("SITE_").removesuffix("_USER").lower()}


@c.tool()
async def list_fields(ctx: Context, site_url: str | None = None) -> dict[str, Any]:
    """What a search report takes: dimensions, metrics, search types, aggregation types, data states and filter
    operators (the same for every property)."""
    return {
        "dimensions": [
            {"name": "date", "about": "the day, YYYY-MM-DD, in Pacific Time"},
            {"name": "hour", "about": "the hour (ISO time, Pacific Time); only the last 10 days, needs data_state "
                                      "hourly_all"},
            {"name": "query", "about": "what was searched (not for discover or google_news)"},
            {"name": "page", "about": "the URL shown in the result"},
            {"name": "country", "about": "ISO 3166-1 alpha-3 country code, lower case (ind, usa, gbr)"},
            {"name": "device", "about": "DESKTOP, MOBILE or TABLET"},
            {"name": "search_appearance", "about": "the result feature (rich result, video, AMP...); can't be "
                                                   "combined with other dimensions except date"},
            {"name": "branded", "about": "BRANDED or NON_BRANDED: whether the query names the brand"}],
        "metrics": [{"name": k, "about": v} for k, v in METRICS.items()],
        "search_types": sorted(SEARCH_TYPES),
        "aggregation_types": sorted(AGGREGATION),
        "data_states": {"final": "complete days only (the default)", "all": "includes the last, still incomplete "
                        "days", "hourly_all": "hourly data, full and partial (needed for the hour dimension)"},
        "filter_ops": sorted(OPS) + ["in"],
        "filterable": sorted(FILTERABLE),
        "limits": {"rows_per_request": PAGE, "history": "about 16 months", "delay": "about 2 days"},
    }


def _regex_any(values: list[str]) -> str:
    return "^(" + "|".join(re.escape(v) for v in values) + ")$"


def _filter_group(filters: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """[{field, op, value}] -> one Search Console filter group (all must match)."""
    flts: list[dict[str, Any]] = []
    lists: list[dict[str, Any]] = []
    for f in filters or []:
        field = str(f.get("field") or f.get("dimension") or "").strip().lower()
        op = str(f.get("op") or "=").strip().lower()
        value = f.get("value")
        if field not in FILTERABLE:
            raise ToolError(f"Can't filter on '{field}'. Filterable: {', '.join(sorted(FILTERABLE))}.")
        dim = DIMENSIONS[field]
        if field == "branded" and op != "=":                   # Google takes only equals on the branded split
            raise ToolError("The branded filter takes only = (branded or non_branded).")
        if op == "in":
            vals = [str(v) for v in (value if isinstance(value, list) else [value]) if str(v).strip()][:1000]
            if not vals:
                raise ToolError(f"The 'in' filter on {field} needs at least one value.")
            if field in ("country", "device"):
                lists.append({"dimension": dim, "expressions": vals})
            else:                                   # other dimensions take one value per filter: a regex of them
                flts.append({"dimension": dim, "operator": "INCLUDING_REGEX", "expression": _regex_any(vals)})
            continue
        if op not in OPS:
            raise ToolError(f"Filter op '{op}' isn't supported (use {', '.join(sorted(OPS))} or in).")
        if value is None or str(value) == "":
            raise ToolError(f"The filter on {field} needs a value.")
        flts.append({"dimension": dim, "operator": OPS[op],
                     "expression": str(value).upper() if field == "branded" else str(value)})   # BRANDED / NON_BRANDED
    if not flts and not lists:
        return None
    names = {f["dimension"] for f in flts}
    if DIMENSIONS["branded"] in names and DIMENSIONS["query"] in names:
        raise ToolError("Google doesn't take a branded filter together with a query filter: use one of them.")
    g: dict[str, Any] = {"groupType": "AND"}
    if flts:
        g["filters"] = flts
    if lists:
        g["filterLists"] = lists
    return g


def _key(dim: str, v: Any) -> Any:
    if dim == "country":
        return str(v).lower()
    return v


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, site_url: str, start_date: str, end_date: str,
                     dimensions: list[str] | None = None, search_type: str = "web",
                     filters: list[dict[str, Any]] | None = None, aggregation_type: str = "auto",
                     data_state: str = "final", limit: int = 25000, with_totals: bool = True,
                     deadline: float | None = None) -> dict[str, Any]:
    """Organic search performance for one property. Dates YYYY-MM-DD (Pacific Time; about 16 months back).
    dimensions: any of date, hour, query, page, country, device, search_appearance, branded (none: one total row).
    search_type: web (default), image, video, news, discover, google_news, web_multimodal.
    filters: [{field, op (=, !=, contains, not_contains, regex, not_regex, in), value}], all must match.
    aggregation_type: auto, by_property, by_page. data_state: final (default), all, hourly_all.
    Rows carry site_url, one key per dimension, clicks, impressions, ctr (%) and position (1 is the top), sorted by
    clicks. `totals` is the property's own total for the range and filters: it counts anonymised queries the rows
    leave out, so it can be higher than the rows add up to."""
    site = c.allow(site_url)
    for d in (start_date, end_date):
        if not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a date Search Console takes (YYYY-MM-DD).")
    if str(start_date) > str(end_date):
        raise ToolError("start_date is after end_date.")
    dims = [str(d).strip().lower() for d in (dimensions or []) if str(d).strip()]
    for d in dims:
        if d not in DIMENSIONS:
            raise ToolError(f"'{d}' isn't a Search Console dimension. Use: {', '.join(DIMENSIONS)}.")
    if len(set(dims)) != len(dims):
        raise ToolError("A dimension is listed twice.")
    st = str(search_type or "web").strip().lower()
    if st not in SEARCH_TYPES:
        raise ToolError(f"search_type '{search_type}' isn't one of {', '.join(sorted(SEARCH_TYPES))}.")
    if st in NO_QUERY and "query" in dims:
        raise ToolError(f"{st} results have no query dimension (Google doesn't report the queries).")
    ds = str(data_state or "final").strip().lower()
    if ds not in DATA_STATES:
        raise ToolError(f"data_state '{data_state}' isn't one of {', '.join(sorted(DATA_STATES))}.")
    if "hour" in dims and ds != "hourly_all":
        ds = "hourly_all"                           # the API requires it for the hour dimension
    agg = str(aggregation_type or "auto").strip().lower()
    if agg not in AGGREGATION:
        raise ToolError(f"aggregation_type '{aggregation_type}' isn't one of {', '.join(sorted(AGGREGATION))}.")
    group = _filter_group(filters)
    if agg == "by_property" and ("page" in dims or any(str(f.get("field", "")).lower() == "page" for f in filters or [])):
        raise ToolError("by_property can't be used when grouping or filtering by page (use auto or by_page).")
    cap = max(1, min(int(limit or PAGE), c.max_rows))
    body: dict[str, Any] = {"startDate": start_date, "endDate": end_date, "type": SEARCH_TYPES[st],
                            "dataState": DATA_STATES[ds], "aggregationType": AGGREGATION[agg]}
    if dims:
        body["dimensions"] = [DIMENSIONS[d] for d in dims]
    if group:
        body["dimensionFilterGroups"] = [group]
    url = f"{BASE}/webmasters/v3/sites/{_enc(site)}/searchAnalytics/query"
    rows: list[dict[str, Any]] = []
    meta: dict[str, Any] = {}
    agg_used = ""
    start, cut = 0, False
    while len(rows) < cap:
        page = await c.json("POST", url, headers=_auth(),
                            json={**body, "rowLimit": min(PAGE, cap - len(rows)), "startRow": start})
        got = page.get("rows") or []
        for r in got:
            row: dict[str, Any] = {"site_url": site}
            for d, v in zip(dims, r.get("keys") or []):
                row[d] = _key(d, v)
            row.update(clicks=int(r.get("clicks") or 0), impressions=int(r.get("impressions") or 0),
                       ctr=round(float(r.get("ctr") or 0.0) * 100, 4), position=round(float(r.get("position") or 0.0), 2))
            rows.append(row)
        meta = page.get("metadata") or meta
        agg_used = page.get("responseAggregationType") or agg_used
        start += len(got)
        if len(got) < min(PAGE, cap - (len(rows) - len(got))):
            break
        if current().left() < 15:
            cut = True
            break
    out = c.rows_out(rows[:cap], site_url=site, search_type=st, aggregation=str(agg_used).lower() or agg)
    if len(rows) >= cap and not cut:
        out["partial_note"] = (f"The first {cap} rows (sorted by clicks) are returned; there may be more. Add a "
                               "filter or fewer dimensions to see the rest.")
    if cut:
        out["partial_note"] = f"Stopped after {len(rows)} rows to stay within time; ask for a shorter range."
    notes = []
    if with_totals and dims:
        t = await c.json("POST", url, headers=_auth(), json={**{k: v for k, v in body.items() if k != "dimensions"},
                                                             "rowLimit": 1, "startRow": 0})
        tr = (t.get("rows") or [{}])[0]
        out["totals"] = {"clicks": int(tr.get("clicks") or 0), "impressions": int(tr.get("impressions") or 0),
                         "ctr": round(float(tr.get("ctr") or 0.0) * 100, 4), "position": round(float(tr.get("position") or 0.0), 2)}
        if {"query", "page"} & set(dims):
            notes.append("Google leaves out anonymised (rare) queries from rows grouped by query or page, so the rows "
                         "add up to less than `totals`.")
    elif not dims and rows:
        out["totals"] = {k: rows[0][k] for k in ("clicks", "impressions", "ctr", "position")}
    if meta.get("firstIncompleteDate"):
        notes.append(f"Data from {meta['firstIncompleteDate']} on is still incomplete.")
    if meta.get("firstIncompleteHour"):
        notes.append(f"Hourly data from {meta['firstIncompleteHour']} on is still incomplete.")
    if dims:
        notes.append("position is an average weighted by impressions; don't average it across rows.")
    if notes:
        out["notes"] = notes
    return out


def _verdict(v: Any) -> str:
    return str(v or "").removeprefix("VERDICT_").lower() or "unknown"


@c.tool()
async def inspect_url(ctx: Context, site_url: str, url: str, language_code: str = "en-US") -> dict[str, Any]:
    """How Google sees one URL of a property (the URL Inspection tool): whether it is on Google and why not,
    coverage state, Google's and the page's canonical, last crawl and as which crawler, robots.txt and fetch result,
    the sitemaps and pages that point to it, mobile usability, rich results and AMP. About 2,000 inspections a day
    per property."""
    site = c.allow(site_url)
    u = str(url or "").strip()
    if not re.match(r"^https?://", u):
        raise ToolError("Give the full URL to inspect, starting with https://.")
    if site.startswith("sc-domain:"):
        host = re.sub(r"^https?://", "", u).split("/", 1)[0].lower()
        dom = site.removeprefix("sc-domain:").lower()
        if host != dom and not host.endswith("." + dom):
            raise ToolError(f"{u} isn't part of the property {site}.")
    elif not u.startswith(site):
        raise ToolError(f"{u} isn't part of the property {site}.")
    r = await c.json("POST", f"{BASE}/v1/urlInspection/index:inspect", headers=_auth(),
                     json={"inspectionUrl": u, "siteUrl": site, "languageCode": language_code or "en-US"})
    res = r.get("inspectionResult") or {}
    ix = res.get("indexStatusResult") or {}
    mob = res.get("mobileUsabilityResult") or {}
    rich = res.get("richResultsResult") or {}
    amp = res.get("ampResult") or {}
    out: dict[str, Any] = {
        "site_url": site, "url": u, "link": res.get("inspectionResultLink"),
        "index": {"verdict": _verdict(ix.get("verdict")), "coverage": ix.get("coverageState"),
                  "indexing": str(ix.get("indexingState") or "").lower() or None,
                  "robots_txt": str(ix.get("robotsTxtState") or "").lower() or None,
                  "fetch": str(ix.get("pageFetchState") or "").lower() or None,
                  "last_crawl": ix.get("lastCrawlTime"), "crawled_as": str(ix.get("crawledAs") or "").lower() or None,
                  "google_canonical": ix.get("googleCanonical"), "user_canonical": ix.get("userCanonical"),
                  "sitemaps": list(ix.get("sitemap") or []), "referring_urls": list(ix.get("referringUrls") or [])},
    }
    if mob:
        out["mobile"] = {"verdict": _verdict(mob.get("verdict")),
                         "issues": [i.get("message") or i.get("issueType") for i in mob.get("issues") or []]}
    if rich:
        out["rich_results"] = {"verdict": _verdict(rich.get("verdict")),
                               "items": [{"type": d.get("richResultType"),
                                          "issues": [{"message": x.get("issueMessage"),
                                                      "severity": str(x.get("severity") or "").lower()}
                                                     for it in d.get("items") or [] for x in it.get("issues") or []]}
                                         for d in rich.get("detectedItems") or []]}
    if amp:
        out["amp"] = {"verdict": _verdict(amp.get("verdict")), "url": amp.get("ampUrl"),
                      "index_verdict": _verdict(amp.get("ampIndexStatusVerdict")),
                      "issues": [i.get("issueMessage") for i in amp.get("issues") or []]}
    return out


def _sitemap(s: dict[str, Any]) -> dict[str, Any]:
    return {"path": s.get("path"), "type": str(s.get("type") or "").lower() or None,
            "last_submitted": s.get("lastSubmitted"), "last_downloaded": s.get("lastDownloaded"),
            "pending": bool(s.get("isPending")), "index": bool(s.get("isSitemapsIndex")),
            "errors": int(s.get("errors") or 0), "warnings": int(s.get("warnings") or 0),
            "contents": [{"type": str(x.get("type") or "").lower(), "submitted": int(x.get("submitted") or 0)}
                         for x in s.get("contents") or []]}


@c.tool()
async def list_sitemaps(ctx: Context, site_url: str, sitemap_index: str | None = None) -> dict[str, Any]:
    """The sitemaps submitted for a property (or listed in one sitemap index): when submitted and last read, errors,
    warnings and how many URLs of each kind each lists."""
    site = c.allow(site_url)
    params = {"sitemapIndex": sitemap_index} if sitemap_index else None
    r = await c.json("GET", f"{BASE}/webmasters/v3/sites/{_enc(site)}/sitemaps", headers=_auth(), params=params)
    maps = [_sitemap(s) for s in r.get("sitemap") or []]
    return {"site_url": site, "sitemaps": maps, "count": len(maps)}


@c.tool()
async def get_sitemap(ctx: Context, site_url: str, sitemap_url: str) -> dict[str, Any]:
    """One submitted sitemap of a property, by its URL."""
    site = c.allow(site_url)
    s = await c.json("GET", f"{BASE}/webmasters/v3/sites/{_enc(site)}/sitemaps/{_enc(str(sitemap_url).strip())}",
                     headers=_auth())
    return {"site_url": site, **_sitemap(s)}


CHANGES = {"add_site": "add a property (it is added unverified: verify it in Search Console)",
           "delete_site": "remove a property from this login's Search Console",
           "submit_sitemap": "submit (or resubmit) a sitemap of a property",
           "delete_sitemap": "delete a submitted sitemap of a property"}


@c.write_tool(destructive=True)
async def search_console_change(ctx: Context, action: str, site_url: str, sitemap_url: str | None = None) -> dict[str, Any]:
    """One Search Console change, on a change the person approved. action: add_site (a new property, by siteUrl:
    "sc-domain:example.com" or "https://www.example.com/"; it starts unverified), delete_site, submit_sitemap or
    delete_sitemap (with sitemap_url, a full URL on the property)."""
    if action not in CHANGES:
        raise ToolError(f"action must be one of {', '.join(CHANGES)}.")
    site = _site(site_url)
    if not (site.startswith("sc-domain:") or re.match(r"^https?://[^/]+/", site)):
        raise ToolError('site_url must be "sc-domain:example.com" or a URL prefix ending in "/" '
                        '("https://www.example.com/").')
    if action != "add_site":                       # a new property isn't switched on yet: every other change needs it
        site = c.allow(site)
    base = f"{BASE}/webmasters/v3/sites/{_enc(site)}"
    if action in ("submit_sitemap", "delete_sitemap"):
        sm = str(sitemap_url or "").strip()
        if not sm.startswith(("http://", "https://")):
            raise ToolError("sitemap_url: the sitemap's full URL.")
        url, method = f"{base}/sitemaps/{_enc(sm)}", "PUT" if action == "submit_sitemap" else "DELETE"
    else:
        sm, url, method = None, base, "PUT" if action == "add_site" else "DELETE"
    r = await c.request(method, url, headers=_auth(), retries=0, ok=(403,))
    if r.status_code == 403:
        try:
            msg = (r.json().get("error") or {}).get("message") or ""
        except ValueError:
            msg = ""
        if "scope" in msg.lower():
            raise ToolError("Google refused: this login gave venxr read-only access to Search Console (the sign-in "
                            "asks for webmasters.readonly). Adding or removing properties and sitemaps needs the "
                            "webmasters scope in the Search Console sign-in first.")
        raise ToolError(f"Google Search Console: {msg or 'not allowed'} (HTTP 403)")
    out: dict[str, Any] = {"action": action, "site_url": site, "ok": True, "done": CHANGES[action]}
    if sm:
        out["sitemap_url"] = sm
    return out


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
