"""X Ads connector (MCP server). Read-only.

Tools:
- list_accounts: the ads accounts this login can read (GET accounts), with currency from their funding instruments
- run_report: performance by account, campaign, line item (adset) or promoted post (ad) over a date range, in
  venxr's shared column names. Ranges up to 7 days use the synchronous stats endpoint; longer ones start
  asynchronous stats jobs and return {status: "running", report_ref} when they take longer than wait_s
- get_report: collect a report started earlier (report_ref) and return its rows when it's done
- get_setup: campaigns, line items (ad groups) and promoted posts as they are set up, in the shared setup shape
  (kit/setup.py) for QC

Every request is signed with OAuth 1.0a (HMAC-SHA1, RFC 5849): the Ads API takes nothing else. The person's access
token and secret arrive as X-Platform-Token and X-Platform-Token-Secret; the install's app key and secret as
X-Consumer-Key and X-Consumer-Secret.
"""
from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from datetime import date, timedelta
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit

import httpx
from kit import ApiError, Connector, Context, ToolError, current
from kit import describe as D
from kit import setup as S

BASE = os.getenv("X_ADS_API_URL", "https://ads-api.x.com").rstrip("/")
VERSION = os.getenv("X_ADS_API_VERSION", "12").strip("/")
REPORT_HOSTS = {h.strip() for h in os.getenv("X_ADS_REPORT_HOSTS", "ton.twimg.com").split(",") if h.strip()}
POLL_S = float(os.getenv("X_ADS_POLL_S", "5"))
MAX_JOBS = int(os.getenv("X_ADS_MAX_JOBS", "80"))       # per account; X runs at most 100 jobs per account at once
SYNC_DAYS, ASYNC_DAYS = 7, 90                             # longest range of the sync endpoint and of one job
_ID = re.compile(r"^[0-9a-zA-Z]{1,24}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_JOB = r"[0-9a-zA-Z]{1,24}-\d{1,25}-\d{8}"
_REF = re.compile(rf"^x1\.(account|campaign|adset|ad)\.([01])\.({_JOB}(?:~{_JOB}){{0,3999}})$")

c = Connector("x_ads", "X Ads", account_key="account_id",
              instructions="Read-only access to X Ads: ads accounts and performance reports.")

# venxr level -> the stats entity whose numbers make the rows (account = its campaigns added up)
ENTITY = {"account": "CAMPAIGN", "campaign": "CAMPAIGN", "adset": "LINE_ITEM", "ad": "PROMOTED_TWEET"}
# Conversion and non-conversion metrics go in separate requests (X's analytics guide)
GROUPS = ("ENGAGEMENT,BILLING,VIDEO", "WEB_CONVERSION")
PLACEMENTS = {"ALL_ON_TWITTER", "PUBLISHER_NETWORK", "SPOTLIGHT", "TREND"}
# stats metric -> column (counts)
COUNTS = {"impressions": "impressions", "clicks": "clicks", "url_clicks": "url_clicks",
          "engagements": "engagements", "billed_engagements": "billed_engagements",
          "video_total_views": "video_views"}
# WEB_CONVERSION metric -> column. conversions = the sum of these five (X's definition of total conversions)
CONVERSIONS = {"conversion_purchases": "purchases", "conversion_sign_ups": "sign_ups",
               "conversion_site_visits": "site_visits", "conversion_downloads": "downloads",
               "conversion_custom": "custom_conversions"}


# ----------------------------------------------------------------------------- OAuth 1.0a (RFC 5849)
def _enc(v: Any) -> str:
    return quote(str(v), safe="~")


def signature(method: str, url: str, params: list[tuple[str, str]], consumer_secret: str,
              token_secret: str) -> str:
    """HMAC-SHA1 signature of a request. url without its query; params = query/body params + oauth_* params."""
    u = urlsplit(url)
    host = (u.hostname or "").lower()
    port = u.port
    if port and not ((u.scheme == "https" and port == 443) or (u.scheme == "http" and port == 80)):
        host = f"{host}:{port}"
    base_url = f"{u.scheme.lower()}://{host}{u.path or '/'}"
    norm = "&".join(f"{k}={v}" for k, v in sorted((_enc(k), _enc(v)) for k, v in params))
    base = "&".join((method.upper(), _enc(base_url), _enc(norm)))
    key = f"{_enc(consumer_secret)}&{_enc(token_secret)}".encode()
    return base64.b64encode(hmac.new(key, base.encode(), hashlib.sha1).digest()).decode()


def oauth_header(method: str, url: str, consumer_key: str, consumer_secret: str, token: str, token_secret: str,
                 nonce: str | None = None, timestamp: str | None = None) -> str:
    """The Authorization header for one request (query parameters are read from url)."""
    u = urlsplit(url)
    oauth = {"oauth_consumer_key": consumer_key, "oauth_nonce": nonce or secrets.token_hex(16),
             "oauth_signature_method": "HMAC-SHA1", "oauth_timestamp": timestamp or str(int(time.time())),
             "oauth_version": "1.0", **({"oauth_token": token} if token else {})}
    params = parse_qsl(u.query, keep_blank_values=True) + list(oauth.items())
    oauth["oauth_signature"] = signature(method, u._replace(query="", fragment="").geturl(), params,
                                         consumer_secret, token_secret)
    return "OAuth " + ", ".join(f'{_enc(k)}="{_enc(v)}"' for k, v in sorted(oauth.items()))


class _OAuth(httpx.Auth):
    """Signs each attempt afresh (new nonce and timestamp), so the kit's retries stay valid."""

    def __init__(self, ck: str, cs: str, tok: str, ts: str):
        self.k = (ck, cs, tok, ts)

    def auth_flow(self, request: httpx.Request):
        request.headers["Authorization"] = oauth_header(request.method, str(request.url), *self.k)
        yield request


def _auth() -> _OAuth:
    call = current()
    ts = call.header("x-platform-token-secret")
    if not ts:
        raise ToolError("X Ads isn't fully connected (the access token secret is missing). Ask the user to "
                        "reconnect X Ads on the venxr dashboard.")
    ck, cs = call.header("x-consumer-key"), call.header("x-consumer-secret")
    if not (ck and cs):
        raise ToolError("X Ads app keys aren't set up on this venxr install (X-Consumer-Key and X-Consumer-Secret).")
    return _OAuth(ck, cs, call.token, ts)


def _xmsg(r: httpx.Response) -> str:
    """X's error shape: {errors: [{code, message, parameter?}]}."""
    try:
        body = r.json()
    except ValueError:
        return (r.text or "").strip()[:200] or f"HTTP {r.status_code}"
    errs = body.get("errors") if isinstance(body, dict) else None
    if isinstance(errs, list) and errs and isinstance(errs[0], dict):
        e = errs[0]
        return str(e.get("message") or e.get("code") or f"HTTP {r.status_code}")
    return f"HTTP {r.status_code}"


async def _api(method: str, path: str, params: dict[str, Any] | None = None) -> Any:
    r = await c.request(method, f"{BASE}/{VERSION}/{path}", params=params, auth=_auth(),
                        ok=(400, 401, 403, 404, 422))
    if r.status_code >= 400:
        raise ApiError(_xmsg(r), r.status_code)
    try:
        return r.json() if r.content else {}
    except ValueError:
        raise ApiError("the API sent an answer that isn't JSON", r.status_code) from None


async def _pages(path: str, params: dict[str, Any], limit: int = 50) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cursor = None
    for _ in range(limit):
        page = await _api("GET", path, {**params, **({"cursor": cursor} if cursor else {})})
        out += [x for x in page.get("data") or [] if isinstance(x, dict)]
        cursor = page.get("next_cursor")
        if not cursor:
            break
    else:
        S.cut(path.rsplit("/", 1)[-1], len(out))
    return out


# ----------------------------------------------------------------------------- accounts
async def _currency(aid: str) -> str | None:
    """X accounts carry no currency; their funding instruments do."""
    fis = await _pages(f"accounts/{aid}/funding_instruments", {"count": 1000}, limit=2)
    curs = [f.get("currency") for f in fis if f.get("currency") and not f.get("deleted")]
    return curs[0] if curs else None


@c.tool()
async def list_accounts(ctx: Context) -> dict[str, Any]:
    """Every X ads account this login can read, with its currency (from its funding instruments), time zone and
    approval status."""
    _auth()
    raw = await _pages("accounts", {"count": 1000})
    out = [{"id": str(a.get("id")), "name": a.get("name"), "currency": None, "timezone": a.get("timezone"),
            "status": "DELETED" if a.get("deleted") else a.get("approval_status"),
            "business_id": a.get("business_id"), "business_name": a.get("business_name")}
           for a in raw if a.get("id")]
    out = c.only_allowed(sorted(out, key=lambda a: (str(a.get("name") or ""), a["id"])))
    sem = asyncio.Semaphore(4)

    async def fill(a: dict[str, Any]) -> None:
        async with sem:
            try:
                a["currency"] = await _currency(a["id"])
            except ApiError as e:
                if e.status == 401:
                    raise
                current().notes.append(f"Account {a['name'] or a['id']}: currency not read ({e}).")
    await asyncio.gather(*(fill(a) for a in out[:200]))
    return {"accounts": out, "count": len(out)}


async def _with_details(acct: dict[str, Any]) -> dict[str, Any]:
    """Name and currency from X when the caller didn't send them."""
    aid = acct["id"]
    name, cur = acct.get("name"), acct.get("currency")
    if not name:
        a = (await _api("GET", f"accounts/{aid}")).get("data") or {}
        name = a.get("name")
    if not cur:
        cur = await _currency(aid)
    return {**acct, "name": name, "currency": cur}


# ----------------------------------------------------------------------------- stats
def _windows(start: date, end_excl: date, size: int) -> list[tuple[date, date]]:
    out, s = [], start
    while s < end_excl:
        e = min(s + timedelta(days=size), end_excl)
        out.append((s, e))
        s = e
    return out


async def _active(aid: str, entity: str, s: date, e: date) -> dict[str, list[str]]:
    """placement -> ids of the entities with activity in [s, e). Dates alone mean midnight in the account's time
    zone (X's analytics guide), which DAY granularity needs."""
    body = await _api("GET", f"stats/accounts/{aid}/active_entities",
                      {"entity": entity, "start_time": s.isoformat(), "end_time": e.isoformat()})
    out: dict[str, list[str]] = {}
    for x in body.get("data") or []:
        eid = str(x.get("entity_id") or "")
        if not eid:
            continue
        for p in x.get("placements") or ["ALL_ON_TWITTER"]:
            if p in PLACEMENTS and eid not in out.setdefault(p, []):
                out[p].append(eid)
    return out


def _requests(entity: str, active: dict[str, list[str]], s: date, e: date, by_day: bool) -> list[dict[str, str]]:
    """One stats request per placement, 20 ids and metric set (conversion metrics on their own)."""
    out = []
    for p in sorted(active):
        ids = active[p]
        for k in range(0, len(ids), 20):
            for groups in GROUPS:
                out.append({"entity": entity, "entity_ids": ",".join(ids[k:k + 20]), "start_time": s.isoformat(),
                            "end_time": e.isoformat(), "granularity": "DAY" if by_day else "TOTAL",
                            "placement": p, "metric_groups": groups})
    return out


def _n(v: Any, i: int) -> float:
    """Value i of a metric's time series (null = didn't serve)."""
    if isinstance(v, list):
        v = v[i] if i < len(v) else None
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _conv(v: Any, i: int) -> tuple[float, float]:
    """(count, sale amount) of one web conversion metric. X documents these as objects holding the count with its
    sale amount and order quantity; a bare series is read as the count."""
    if isinstance(v, dict):
        if v.get("metric") is not None:
            n = _n(v.get("metric"), i)
        else:
            n = _n(v.get("post_view"), i) + _n(v.get("post_engagement"), i)
        return n, _n(v.get("sale_amount"), i)
    return _n(v, i), 0.0


def _merge(acc: dict[tuple[str, str | None], dict[str, float]], body: dict[str, Any], start: date,
           by_day: bool) -> None:
    """Add one stats answer (sync response or job file: same shape) into acc[(entity id, date)]."""
    n = int(body.get("time_series_length") or 1)
    for item in body.get("data") or []:
        eid = str(item.get("id") or "")
        for seg in item.get("id_data") or []:
            m = seg.get("metrics") or {}
            for i in range(n if by_day else 1):
                day = (start + timedelta(days=i)).isoformat() if by_day else None
                t = acc.setdefault((eid, day), {})
                t["spend_micro"] = t.get("spend_micro", 0.0) + _n(m.get("billed_charge_local_micro"), i)
                for metric, col in COUNTS.items():
                    t[col] = t.get(col, 0.0) + _n(m.get(metric), i)
                for metric, col in CONVERSIONS.items():
                    cnt, sale = _conv(m.get(metric), i)
                    t[col] = t.get(col, 0.0) + cnt
                    t["conversions"] = t.get("conversions", 0.0) + cnt
                    t["conversion_value"] = t.get("conversion_value", 0.0) + sale


async def _sync(aid: str, entity: str, start: date, end_excl: date, by_day: bool) -> dict:
    acc: dict[tuple[str, str | None], dict[str, float]] = {}
    for s, e in _windows(start, end_excl, SYNC_DAYS):
        for p in _requests(entity, await _active(aid, entity, s, e), s, e, by_day):
            _merge(acc, await _api("GET", f"stats/accounts/{aid}", p), s, by_day)
    return acc


async def _start_jobs(aid: str, entity: str, start: date, end_excl: date, by_day: bool) -> list[tuple[str, date]]:
    plan = []
    for s, e in _windows(start, end_excl, ASYNC_DAYS):
        plan += [(p, s) for p in _requests(entity, await _active(aid, entity, s, e), s, e, by_day)]
    if len(plan) > MAX_JOBS:
        raise ToolError(f"Account {aid} would need {len(plan)} X report jobs (at most {MAX_JOBS}). Ask for a "
                        "shorter date range or a higher level.")
    jobs = []
    for p, s in plan:
        j = (await _api("POST", f"stats/jobs/accounts/{aid}", p)).get("data") or {}
        jid = str(j.get("id_str") or j.get("id") or "")
        if not jid.isdigit():
            raise ToolError("X didn't start the report job.")
        jobs.append((jid, s))
    return jobs


async def _download(url: str) -> dict[str, Any]:
    u = urlsplit(url)
    if (u.scheme not in ("https", "http") or u.hostname not in REPORT_HOSTS
            or (u.scheme == "http" and u.hostname not in ("127.0.0.1", "localhost"))):
        raise ToolError("X sent a report link venxr doesn't download from.")
    r = await c.request("GET", url)
    raw = r.content
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except ValueError:
        raise ToolError("X sent a report file venxr couldn't read.") from None


# ----------------------------------------------------------------------------- names and rows
async def _lookup(aid: str, path: str, key: str, ids: list[str], extra: dict[str, Any] | None = None
                  ) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for k in range(0, len(ids), 200):
        params = {key: ",".join(ids[k:k + 200]), "count": 1000, "with_deleted": "true", **(extra or {})}
        for x in await _pages(f"accounts/{aid}/{path}", params, limit=5):
            out[str(x.get("id"))] = x
    return out


async def _tweets(aid: str, ids: list[str]) -> dict[str, str]:
    """tweet id -> a short name (the ad's name, else its text). Best effort: a failure only drops the names."""
    out: dict[str, str] = {}
    try:
        for k in range(0, len(ids), 100):
            body = await _api("GET", f"accounts/{aid}/tweets", {"tweet_ids": ",".join(ids[k:k + 100]),
                                                                 "tweet_type": "PUBLISHED", "trim_user": "true"})
            for t in body.get("data") or []:
                tid = str(t.get("tweet_id") or t.get("id_str") or t.get("id") or "")
                text = " ".join(str(t.get("name") or t.get("full_text") or t.get("text") or "").split())
                out[tid] = text[:100]
    except ApiError as e:
        if e.status == 401:
            raise
        current().notes.append(f"Account {aid}: post texts not read ({e}).")
    return out


async def _names(aid: str, level: str, ids: list[str]) -> tuple[dict[str, dict[str, Any]], str | None]:
    """entity id -> {campaign_*, adset_*, ad_*} columns, and a currency seen on the objects."""
    if not ids:
        return {}, None
    pts = await _lookup(aid, "promoted_tweets", "promoted_tweet_ids", ids) if level == "ad" else {}
    li_ids = ids if level == "adset" else sorted({str(p["line_item_id"]) for p in pts.values()
                                                   if p.get("line_item_id")})
    lis = await _lookup(aid, "line_items", "line_item_ids", li_ids) if level in ("adset", "ad") and li_ids else {}
    camp_ids = ids if level in ("account", "campaign") else sorted({str(x["campaign_id"]) for x in lis.values()
                                                                     if x.get("campaign_id")})
    camps = await _lookup(aid, "campaigns", "campaign_ids", camp_ids) if camp_ids else {}
    tweets = await _tweets(aid, sorted({str(p["tweet_id"]) for p in pts.values() if p.get("tweet_id")})) \
        if pts else {}
    cur = next((x.get("currency") for x in [*camps.values(), *lis.values()] if x.get("currency")), None)

    def camp(cid: str) -> dict[str, Any]:
        x = camps.get(cid) or {}
        return {"campaign_id": cid or None, "campaign_name": x.get("name"), "campaign_status": x.get("entity_status")}

    def item(lid: str) -> dict[str, Any]:
        x = lis.get(lid) or {}
        return {**camp(str(x.get("campaign_id") or "")), "adset_id": lid or None, "adset_name": x.get("name"),
                "adset_status": x.get("entity_status")}

    out: dict[str, dict[str, Any]] = {}
    for i in ids:
        if level == "campaign":
            out[i] = camp(i)
        elif level == "adset":
            out[i] = item(i)
        elif level == "ad":
            p = pts.get(i) or {}
            tid = str(p.get("tweet_id") or "")
            out[i] = {**item(str(p.get("line_item_id") or "")), "ad_id": i, "ad_name": tweets.get(tid, ""),
                      "ad_status": p.get("entity_status"), "tweet_id": tid or None}
    return out, cur


def _metrics(t: dict[str, float]) -> dict[str, Any]:
    out: dict[str, Any] = {"spend": round(t.get("spend_micro", 0.0) / 1_000_000, 2)}
    for col in ("impressions", "clicks"):
        out[col] = int(t.get(col, 0))
    out["conversions"] = round(t.get("conversions", 0.0), 4)
    out["conversion_value"] = round(t.get("conversion_value", 0.0), 2)
    for col in ("url_clicks", "engagements", "billed_engagements", "video_views"):
        out[col] = int(t.get(col, 0))
    for col in CONVERSIONS.values():
        out[col] = round(t.get(col, 0.0), 4)
    return out


async def _rows(acct: dict[str, Any], level: str, by_day: bool,
                acc: dict[tuple[str, str | None], dict[str, float]]) -> list[dict[str, Any]]:
    aid = acct["id"]
    acc = {k: v for k, v in acc.items() if any(v.values())}           # nothing at all = didn't serve
    if level == "account":                                             # campaigns added up per day
        tot: dict[tuple[str, str | None], dict[str, float]] = {}
        for (_, day), t in acc.items():
            s = tot.setdefault((aid, day), {})
            for k, v in t.items():
                s[k] = s.get(k, 0.0) + v
        acc = tot
    names, cur = await _names(aid, level, sorted({eid for eid, _ in acc})) if level != "account" else ({}, None)
    currency = acct.get("currency") or cur
    rows = []
    for (eid, day), t in acc.items():
        row: dict[str, Any] = {"account_id": aid, "account_name": acct.get("name"), "currency": currency}
        if by_day:
            row["date"] = day
        row.update(names.get(eid) or {})
        row.update(_metrics(t))
        rows.append(row)
    return rows


def _done(rows: list[dict[str, Any]], accts: dict[str, dict[str, Any]], level: str, **extra: Any) -> dict[str, Any]:
    rows.sort(key=lambda r: tuple(str(r.get(k) or "") for k in ("account_id", "date", "campaign_id", "adset_id",
                                                                 "ad_id")))
    curs = sorted({str(r["currency"]) for r in rows if r.get("currency")} or
                  {str(a["currency"]) for a in accts.values() if a.get("currency")})
    return c.rows_out(rows, status="done", currency=curs[0] if len(curs) == 1 else None, level=level, **extra)


# ----------------------------------------------------------------------------- async jobs: wait and collect
async def _collect(jobs: dict[str, list[tuple[str, date]]], wait_s: float) -> dict[str, list] | None:
    """account -> [(job id, window start, file url)] once every job succeeded; None if still running."""
    end = min(current().left() - 10, max(0.0, wait_s))
    t0 = asyncio.get_running_loop().time()
    while True:
        status: dict[str, dict[str, Any]] = {}
        for aid, js in jobs.items():
            ids = [j for j, _ in js]
            for k in range(0, len(ids), 200):
                body = await _api("GET", f"stats/jobs/accounts/{aid}", {"job_ids": ",".join(ids[k:k + 200])})
                for j in body.get("data") or []:
                    status[str(j.get("id_str") or j.get("id"))] = j
        pending = False
        for js in jobs.values():
            for jid, _ in js:
                st = str((status.get(jid) or {}).get("status") or "")
                if st == "SUCCESS":
                    continue
                if st in ("FAILED", "ERROR", "CANCELLED", "CANCELED", "EXPIRED"):
                    raise ToolError("X couldn't build this report. Try a shorter date range or fewer accounts.")
                if not st and jid not in status:
                    raise ToolError("X no longer knows this report; run it again.")
                pending = True
        if not pending:
            return {aid: [(jid, s, status[jid].get("url") or "") for jid, s in js] for aid, js in jobs.items()}
        if asyncio.get_running_loop().time() - t0 + POLL_S > end:
            return None
        await asyncio.sleep(POLL_S)


def _ref(level: str, by_day: bool, jobs: dict[str, list[tuple[str, date]]]) -> str:
    parts = [f"{aid}-{jid}-{s:%Y%m%d}" for aid, js in jobs.items() for jid, s in js]
    return f"x1.{level}.{int(by_day)}." + "~".join(parts)


async def _finish(ref: str, level: str, by_day: bool, accts: dict[str, dict[str, Any]],
                  jobs: dict[str, list[tuple[str, date]]], wait_s: float) -> dict[str, Any]:
    files = await _collect(jobs, wait_s)
    if files is None:
        return {"status": "running", "report_ref": ref, "level": level,
                "note": "X is still building this report. Collect it later with get_report(report_ref)."}
    rows: list[dict[str, Any]] = []
    for aid, fs in files.items():
        acc: dict[tuple[str, str | None], dict[str, float]] = {}
        for _, s, url in fs:
            if url:
                _merge(acc, await _download(url), s, by_day)
        rows += await _rows(accts[aid], level, by_day, acc)
    return _done(rows, accts, level, report_ref=ref)


# ----------------------------------------------------------------------------- tools
def _accounts(accounts: list[dict]) -> dict[str, dict[str, Any]]:
    accts: dict[str, dict[str, Any]] = {}
    for a in accounts or []:
        aid = c.allow(a.get("id"))
        if not _ID.match(aid):
            raise ToolError(f"'{aid}' isn't an X ads account id.")
        accts.setdefault(aid, {**a, "id": aid})
    if not accts:
        raise ToolError("Which accounts? Pass accounts from list_accounts.")
    if len(accts) > 50:
        raise ToolError("Pass up to 50 accounts.")
    return accts


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, accounts: list[dict], start_date: str, end_date: str, level: str = "campaign",
                     by_day: bool = False, wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
    """Performance for up to 50 X ads accounts (as list_accounts returned them) over a date range, optionally per
    day (days in each account's time zone). level: account, campaign, adset (X line item / ad group) or ad
    (promoted post). Columns use venxr's shared names: spend (billed, account currency), impressions, clicks (all
    clicks), conversions (website conversions: purchases + sign-ups + site visits + downloads + custom),
    conversion_value (their sale amounts), plus url_clicks, engagements, billed_engagements, video_views and each
    conversion type. Up to 7 days answers right away; longer ranges run as X report jobs and may return
    {status: running, report_ref} to collect with get_report."""
    _auth()
    accts = _accounts(accounts)
    if level not in ENTITY:
        raise ToolError("level must be account, campaign, adset (line item) or ad (promoted post).")
    for d in (start_date, end_date):
        if not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a YYYY-MM-DD date.")
    try:
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    except ValueError:
        raise ToolError("start_date or end_date isn't a real date.") from None
    if start > end:
        raise ToolError("start_date is after end_date.")
    if (end - start).days >= 3 * 366:
        raise ToolError("Ask for at most three years at a time.")
    end_excl = end + timedelta(days=1)                  # X's end_time is exclusive
    entity = ENTITY[level]
    sem = asyncio.Semaphore(4)

    async def details(a: dict[str, Any]) -> dict[str, Any]:
        async with sem:
            return await _with_details(a)
    accts = dict(zip(accts, await asyncio.gather(*(details(a) for a in accts.values()))))
    if (end_excl - start).days <= SYNC_DAYS:
        async def one(a: dict[str, Any]) -> list[dict[str, Any]]:
            async with sem:
                try:
                    return await _rows(a, level, by_day, await _sync(a["id"], entity, start, end_excl, by_day))
                except ApiError as e:
                    raise ApiError(f"account {a['id']}: {e}", e.status) from None
        parts = await asyncio.gather(*(one(a) for a in accts.values()))
        return _done([r for p in parts for r in p], accts, level)

    async def start_one(a: dict[str, Any]) -> list[tuple[str, date]]:
        async with sem:
            try:
                return await _start_jobs(a["id"], entity, start, end_excl, by_day)
            except ApiError as e:
                raise ApiError(f"account {a['id']}: {e}", e.status) from None
    jobs = dict(zip(accts, await asyncio.gather(*(start_one(a) for a in accts.values()))))
    return await _finish(_ref(level, by_day, jobs), level, by_day, accts, jobs, wait_s)


@c.tool(deadline_arg="deadline")
async def get_report(ctx: Context, report_ref: str, accounts: list[dict], wait_s: float = 40,
                     deadline: float | None = None) -> dict[str, Any]:
    """Collect a report started with run_report (its report_ref and the same accounts)."""
    m = _REF.match(str(report_ref or ""))
    if not m:
        raise ToolError("report_ref isn't one this connector gave out.")
    _auth()
    accts = _accounts(accounts)
    level, by_day = m.group(1), m.group(2) == "1"
    jobs: dict[str, list[tuple[str, date]]] = {}
    for part in m.group(3).split("~"):
        aid, jid, s = part.split("-")
        if aid not in accts:
            raise ToolError("Pass the accounts the report was started for.")
        try:
            jobs.setdefault(aid, []).append((jid, date(int(s[:4]), int(s[4:6]), int(s[6:]))))
        except ValueError:
            raise ToolError("report_ref isn't one this connector gave out.") from None
    accts = {a: await _with_details(accts[a]) for a in jobs}
    return await _finish(report_ref, level, by_day, accts, jobs, wait_s)

# ----------------------------------------------------------------------------- setup (QC)
LABELS = {"campaign": "Campaign", "adset": "Ad group", "ad": "Ad"}
REVIEW = {"ACCEPTED": "APPROVED", "APPROVED": "APPROVED", "REJECTED": "REJECTED", "UNDER_REVIEW": "PENDING",
          "PENDING": "PENDING", "PROCESSING": "PENDING"}
GENDER = {"1": "men", "2": "women"}
_AGE = re.compile(r"^AGE_(\d+)_TO_(\d+)$|^AGE_OVER_(\d+)$")
_KEYWORDS = {"BROAD_KEYWORD", "PHRASE_KEYWORD", "EXACT_KEYWORD", "UNORDERED_KEYWORD"}


def _local(v: Any) -> float | None:
    try:
        return round(int(v) / 1_000_000, 2) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _xstatus(x: dict[str, Any]) -> str | None:
    return "REMOVED" if x.get("deleted") else S.shared_status(x.get("entity_status"))


def _delivery(x: dict[str, Any]) -> str | None:
    v = str(x.get("effective_status") or "").upper()
    return v if v and v != "UNKNOWN" else None


def _xids(vals: list[str] | None) -> list[str]:
    out = [str(v).strip() for v in vals or []]
    bad = [v for v in out if not _ID.match(v)]
    if bad:
        raise ToolError(f"'{bad[0]}' isn't an X id.")
    return out


async def _by_ids(aid: str, path: str, key: str, ids: list[str], base: dict[str, Any]) -> list[dict[str, Any]]:
    """Every object of a list endpoint, 200 filter ids per request (or all when ids is empty)."""
    if not ids:
        return await _pages(f"accounts/{aid}/{path}", base, limit=50)
    out: list[dict[str, Any]] = []
    for k in range(0, len(ids), 200):
        out += await _pages(f"accounts/{aid}/{path}", {**base, key: ",".join(ids[k:k + 200])}, limit=50)
    return out


async def _criteria(aid: str, li_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Targeting criteria per line item (X requires line_item_ids, at most 200 per request)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for k in range(0, len(li_ids), 200):
        for t in await _pages(f"accounts/{aid}/targeting_criteria",
                              {"line_item_ids": ",".join(li_ids[k:k + 200]), "count": 1000}, limit=20):
            if not t.get("deleted"):
                out.setdefault(str(t.get("line_item_id")), []).append(t)
    return out


def _targeting(crit: list[dict[str, Any]]) -> dict[str, Any]:
    t: dict[str, Any] = {k: [] for k in ("countries", "regions", "cities", "languages", "devices", "audiences",
                                         "excluded_audiences", "interests", "keywords", "types")}
    for c_ in crit:
        typ, val = str(c_.get("targeting_type") or ""), str(c_.get("targeting_value") or "")
        name, neg = str(c_.get("name") or val), str(c_.get("operator_type") or "EQ") == "NE"
        if typ and typ not in t["types"]:
            t["types"].append(typ)
        if typ == "LOCATION" and not neg:
            loc = str(c_.get("location_type") or "").upper()
            t["countries" if loc == "COUNTRIES" else "cities" if loc == "CITIES" else "regions"].append(name)
        elif typ == "LANGUAGE" and not neg:
            t["languages"].append(val or name)
        elif typ in ("PLATFORM", "DEVICE", "PLATFORM_VERSION") and not neg:
            t["devices"].append(name)
        elif typ.startswith("CUSTOM_AUDIENCE"):
            t["excluded_audiences" if neg else "audiences"].append(name)
        elif typ == "INTEREST" and not neg:
            t["interests"].append(name)
        elif typ in _KEYWORDS and not neg:
            t["keywords"].append(name)
        elif typ == "GENDER":
            t["gender"] = GENDER.get(val)
        elif typ == "AGE":
            m = _AGE.match(val)
            if m:
                lo = int(m.group(1) or m.group(3))
                t["age_min"] = min(t.get("age_min", lo), lo)
                if m.group(2):
                    t["age_max"] = max(t.get("age_max", 0), int(m.group(2)))
                else:
                    t["age_open"] = True
    if t.pop("age_open", False):
        t.pop("age_max", None)
    return t


def _card(card: dict[str, Any]) -> dict[str, Any]:
    """Landing page, title and CTA of a card: components (cards made with POST cards) or the legacy fields."""
    out = {"url": card.get("website_url"), "title": card.get("title") or card.get("website_title"),
           "cta": card.get("app_cta") or card.get("call_to_action")}
    for comp in card.get("components") or []:
        dest = comp.get("destination") or {}
        if dest.get("url") and not out["url"]:
            out["url"] = dest["url"]
        if comp.get("type") == "DETAILS" and comp.get("title"):
            out["title"] = out["title"] or comp["title"]
        if comp.get("type") == "BUTTON":
            out["cta"] = out["cta"] or (comp.get("label") or {}).get("value")
    return out


async def _posts(aid: str, tweet_ids: list[str]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """(tweet id -> post, card uri -> card): 100 posts and 200 cards per request."""
    posts: dict[str, dict[str, Any]] = {}
    for k in range(0, len(tweet_ids), 100):
        body = await _api("GET", f"accounts/{aid}/tweets", {"tweet_ids": ",".join(tweet_ids[k:k + 100]),
                                                             "tweet_type": "PUBLISHED", "trim_user": "true"})
        for t in body.get("data") or []:
            posts[str(t.get("tweet_id") or t.get("id_str") or t.get("id") or "")] = t
    uris = sorted({str(t["card_uri"]) for t in posts.values() if t.get("card_uri")})
    cards: dict[str, dict[str, Any]] = {}
    for k in range(0, len(uris), 200):
        body = await _api("GET", f"accounts/{aid}/cards/all", {"card_uris": ",".join(uris[k:k + 200]),
                                                                "with_deleted": "true"})
        for cd in body.get("data") or []:
            cards[str(cd.get("card_uri"))] = cd
    return posts, cards


# One level of an ad account at a time, for picking objects: (resource, the filter naming the parent, the parent key).
LIST = {"campaign": ("campaigns", None, None), "adset": ("line_items", "campaign_ids", "campaign_id"),
        "ad": ("promoted_tweets", "line_item_ids", "line_item_id")}


@c.tool()
async def list_objects(ctx: Context, account_id: str, level: str, parent_id: str | None = None,
                       statuses: list[str] | None = None, after: str | None = None, limit: int = 200) -> dict[str, Any]:
    """One level of an ad account, one page at a time: campaigns, line items (level adset; parent_id: a campaign) or
    promoted posts (level ad; parent_id: a line item). Each item: id, name, status (X's entity status: ACTIVE,
    PAUSED, DRAFT) and parent_id. statuses keeps only those. Pass next_after back as after."""
    aid = c.allow(account_id)
    if level not in LIST:
        raise ToolError("level must be campaign, adset (line item) or ad (promoted post).")
    path, by, parent_key = LIST[level]
    if parent_id is not None and by is None:
        raise ToolError("Campaigns have no parent_id.")
    if parent_id is not None and not re.match(r"^[A-Za-z0-9]{1,40}$", str(parent_id)):
        raise ToolError("parent_id is the id of the level above.")
    params = {"count": max(1, min(int(limit), 1000)), **({by: str(parent_id)} if parent_id else {}),
              **({"cursor": after} if after else {})}
    page = await _api("GET", f"accounts/{aid}/{path}", params)
    want = {str(v).upper() for v in statuses or []}
    items = []
    for o in page.get("data") or []:
        if not isinstance(o, dict) or o.get("deleted"):
            continue
        st = str(o.get("entity_status") or "").upper()
        if want and st not in want:
            continue
        name = o.get("name") or (f"Promoted post {o.get('tweet_id') or o.get('id')}" if level == "ad" else "")
        items.append({"id": str(o.get("id")), "name": name, "status": st,
                      "parent_id": str(o.get(parent_key) or "") or None if parent_key else None})
    return {"account_id": aid, "level": level, "items": items, "next_after": page.get("next_cursor") or None}


# What X Ads is for venxr (kit/describe.py): its levels, money unit and how list_objects lists them.
D.register(c, D.describe_answer(
    label="X Ads", color="#111111", money="micros",
    paging={"cursor_out": "next_after", "cursor_in": "after"},
    levels=[{"key": "campaign", "label": "Campaign", "parent": None},
            {"key": "adset", "label": "Line item", "parent": "campaign", "parent_field": "parent_id"},
            {"key": "ad", "label": "Promoted post", "parent": "adset", "parent_field": "parent_id"}],
    list_tool="list_objects",
    inputs={"account": "account_id", "level": "level", "parent": "parent_id", "statuses": "statuses", "cursor": "after"},
    items="items", status="status", active=["ACTIVE"]))


@c.tool(deadline_arg="deadline")
async def get_setup(ctx: Context, account_id: str, levels: list[str] | None = None,
                    campaign_ids: list[str] | None = None, adset_ids: list[str] | None = None,
                    ad_ids: list[str] | None = None, statuses: list[str] | None = None, max_ads: int = 5000,
                    deadline: float | None = None) -> dict[str, Any]:
    """Campaigns, line items (level adset, X's ad groups) and promoted posts (level ad) as they are set up: status
    and effective status, budgets (local currency), funding instrument, objective, goal, bid, flight dates,
    placements, targeting (locations, languages, age, gender, devices, audiences) and each post's card landing
    page, title, CTA and approval status. The shared setup shape (kit/setup.py), for quality checks."""
    aid = c.allow(account_id)
    if not _ID.match(aid):
        raise ToolError(f"'{aid}' isn't an X ads account id.")
    _auth()
    lv, want = S.levels_arg(levels), S.statuses_arg(statuses)
    want_c, want_l, want_p = _xids(campaign_ids), _xids(adset_ids), _xids(ad_ids)
    base: dict[str, Any] = {"count": 1000, **({"with_deleted": "true"} if "REMOVED" in want else {}),
                            **({"with_draft": "true"} if "DRAFT" in want else {})}
    currency = await _currency(aid)
    camps: dict[str, dict[str, Any]] = {}
    for x in await _by_ids(aid, "campaigns", "campaign_ids", want_c, base):
        st = _xstatus(x)
        if not S.keep(st, want):
            continue
        currency = currency or x.get("currency")
        camps[str(x.get("id"))] = S.obj(
            "campaign", id=x.get("id"), name=x.get("name"), status=st, delivery=_delivery(x),
            daily_budget=_local(x.get("daily_budget_amount_local_micro")),
            lifetime_budget=_local(x.get("total_budget_amount_local_micro")),
            start=x.get("start_time"), end=x.get("end_time"),
            extra={"funding_instrument_id": x.get("funding_instrument_id"),
                   "budget_optimization": x.get("budget_optimization"),
                   "reasons_not_servable": x.get("reasons_not_servable") or [], "servable": x.get("servable"),
                   "standard_delivery": x.get("standard_delivery")})
    items: dict[str, dict[str, Any]] = {}
    if ("adset" in lv or "ad" in lv) and camps:
        key, ids = ("line_item_ids", want_l) if want_l else ("campaign_ids", want_c)
        raw = [x for x in await _by_ids(aid, "line_items", key, ids, base) if str(x.get("campaign_id")) in camps
               and S.keep(_xstatus(x), want) and (not want_l or str(x.get("id")) in want_l)]
        crit = await _criteria(aid, [str(x["id"]) for x in raw]) if "adset" in lv else {}
        objectives: dict[str, set[str]] = {}
        for x in raw:
            lid, cid = str(x["id"]), str(x["campaign_id"])
            t = _targeting(crit.get(lid, []))
            if x.get("objective"):
                objectives.setdefault(cid, set()).add(str(x["objective"]))
            items[lid] = S.obj(
                "adset", id=lid, name=x.get("name"), campaign_id=cid, status=_xstatus(x), delivery=_delivery(x),
                objective=x.get("objective"), optimization_goal=x.get("goal"), bid_strategy=x.get("bid_strategy"),
                bid_amount=_local(x.get("bid_amount_local_micro")) or _local(x.get("target_cpa_local_micro")),
                daily_budget=_local(x.get("daily_budget_amount_local_micro")),
                lifetime_budget=_local(x.get("total_budget_amount_local_micro")), start=x.get("start_time"),
                end=x.get("end_time"), countries=t["countries"], regions=t["regions"], cities=t["cities"],
                languages=t["languages"], age_min=t.get("age_min"), age_max=t.get("age_max"),
                genders=t.get("gender") or ("all" if "adset" in lv else None), devices=t["devices"],
                placements=x.get("placements"), audiences=t["audiences"], excluded_audiences=t["excluded_audiences"],
                frequency_cap=x.get("frequency_cap") is not None if "frequency_cap" in x else None,
                extra={"product_type": x.get("product_type"), "pay_by": x.get("pay_by"),
                       "target_cpa": _local(x.get("target_cpa_local_micro")),
                       "primary_web_event_tag": x.get("primary_web_event_tag"),
                       "advertiser_domain": x.get("advertiser_domain"), "creative_source": x.get("creative_source"),
                       "interests": t["interests"], "keywords": t["keywords"], "targeting_types": t["types"]})
        for cid, objs in objectives.items():
            if len(objs) == 1:
                camps[cid]["objective"] = next(iter(objs))
    ads: list[dict[str, Any]] = []
    truncated = False
    if "ad" in lv and items:
        cap = max(1, min(int(max_ads or 5000), 50000))
        key, ids = ("promoted_tweet_ids", want_p) if want_p else ("line_item_ids", sorted(items))
        raw = [x for x in await _by_ids(aid, "promoted_tweets", key, ids, {k: v for k, v in base.items()
                                                                           if k != "with_draft"})
               if str(x.get("line_item_id")) in items and S.keep(_xstatus(x), want)]
        truncated, raw = len(raw) > cap, raw[:cap]
        posts, cards = await _posts(aid, sorted({str(x["tweet_id"]) for x in raw if x.get("tweet_id")}))
        for x in raw:
            lid, tid = str(x["line_item_id"]), str(x.get("tweet_id") or "")
            post = posts.get(tid) or {}
            card = cards.get(str(post.get("card_uri") or "")) or {}
            cd = _card(card)
            text = " ".join(str(post.get("full_text") or post.get("text") or "").split()) or None
            urls = [u.get("expanded_url") for u in (post.get("entities") or {}).get("urls") or [] if isinstance(u, dict)]
            ads.append(S.obj(
                "ad", id=x.get("id"), name=post.get("name") or (text or "")[:100] or None,
                campaign_id=items[lid]["campaign_id"], adset_id=lid, status=_xstatus(x), delivery=_delivery(x),
                review_status=REVIEW.get(str(x.get("approval_status") or "").upper()),
                format=str(card.get("card_type") or ("post" if post else "")).lower() or None,
                headline=cd["title"], body=text, cta=cd["cta"], link_url=cd["url"] or next((u for u in urls if u), None),
                extra={"tweet_id": tid or None, "card_uri": post.get("card_uri"), "card_type": card.get("card_type"),
                       "post_urls": [u for u in urls if u]}))
    return S.setup_result("account_id", aid, currency=currency, labels=LABELS,
                          campaigns=list(camps.values()) if "campaign" in lv else [],
                          adsets=list(items.values()) if "adset" in lv else [], ads=ads, truncated=truncated)


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
