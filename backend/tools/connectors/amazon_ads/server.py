"""Amazon Ads connector (MCP server).

Two kinds of account come from one Amazon login, and both are served here:
- a seller or vendor profile (one per marketplace): Sponsored Products, Brands, Display and Television;
- an Amazon DSP advertiser. Amazon lists a DSP account as a profile of type "agency" that holds advertisers; each
  advertiser is one account here, with the id "<profile id>_<advertiser id>". Its campaigns are orders, its ad sets
  are line items and its ads are creatives. They are read and paused through Amazon Ads API v1
  (/adsApi/v1/query|update/campaigns|adGroups), where an order is a campaign and a line item an ad group, with the
  same ids. The older /dsp/orders and /dsp/lineItems calls are retired: Amazon refuses them.

Tools:
- list_profiles: every account this login can use, in every region: seller and vendor profiles, and the DSP
  advertisers of each DSP profile (type "dsp")
- run_report: start an asynchronous report and wait for it up to `wait_s`; returns the rows, or
  {status: "running", report_ref} to collect later. Sponsored ads: Reporting API v3. DSP: the DSP report API
- get_report: wait for a report started earlier and return its rows when it's done
- run_table: a sponsored-ads table beyond the shared report: keywords and targets, search terms, advertised
  products, purchased products
- list_portfolios: the portfolios of a seller or vendor profile and which campaign sits in which
- writable_fields / get_objects / update_objects: Sponsored Products campaigns, ad groups and product ads; DSP
  orders and line items (status only). Changed only with the write header (an approved card in venxr)
- get_setup: campaigns, ad groups and ads as they are set up (DSP: orders and line items), in the shared setup
  shape (kit/setup.py) for QC

The person's Amazon token (X-Platform-Token) and venxr's client id (X-Client-Id) arrive per request. Profiles the
person didn't switch on are refused (X-Allowed-Accounts). Each profile lives in one region (na, eu, fe), which the
backend passes with every call.
"""
from __future__ import annotations

import asyncio
import gzip
import json
import os
import re
from datetime import date, datetime, timezone
from typing import Any, AsyncIterator
from urllib.parse import urlparse

from kit import ApiError, Connector, Context, ToolError, current, short
from kit import describe as D
from kit import setup as S

REGIONS = {"na": "https://advertising-api.amazon.com", "eu": "https://advertising-api-eu.amazon.com",
           "fe": "https://advertising-api-fe.amazon.com"}
OVERRIDE = os.getenv("AMAZON_ADS_BASE", "").rstrip("/")   # tests: one fake for every region (http://host/{region})
REPORT_HOSTS = tuple(h.strip() for h in os.getenv("AMAZON_REPORT_HOSTS", ".amazonaws.com").split(",") if h.strip())
POLL_S = float(os.getenv("AMAZON_POLL_S", "5"))
MAX_DAYS = 31                                                         # Reporting API v3: one report covers up to 31 days
_ID = re.compile(r"^\d{1,20}$")
_DSP_ACCOUNT = re.compile(r"^(\d{1,20})_([A-Za-z0-9]{1,40})$")       # "<profile id>_<DSP advertiser id>"
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_REPORT = re.compile(r"^[0-9a-fA-F-]{8,64}$")

c = Connector("amazon_ads", "Amazon Ads", account_key="account_id",
              instructions="Amazon Ads: seller and vendor profiles (Sponsored Products, Brands, Display and "
                           "Television) and Amazon DSP advertisers (orders, line items, creatives): reports, "
                           "tables, setup, and approved changes.")


def _base(region: str | None) -> str:
    r = str(region or "").lower()
    if r not in REGIONS:
        raise ToolError("region must be na, eu or fe (it comes with the profile).")
    return OVERRIDE.replace("{region}", r) if OVERRIDE else REGIONS[r]


def _headers(profile_id: str | None = None, content: str | None = None) -> dict[str, str]:
    call = current()
    cid = call.header("x-client-id")
    if not cid:
        raise ToolError("Amazon Ads client id is missing (X-Client-Id).")
    h = {"Authorization": f"Bearer {call.token}", "Amazon-Advertising-API-ClientId": cid}
    if profile_id:
        h["Amazon-Advertising-API-Scope"] = profile_id
    if content:
        h["Content-Type"] = content
        h["Accept"] = content
    return h


def _split(account_id: str) -> tuple[str, str | None]:
    """(profile id, DSP advertiser id or None) of an account id."""
    m = _DSP_ACCOUNT.match(str(account_id or ""))
    return (m.group(1), m.group(2)) if m else (str(account_id or ""), None)


NOT_SPONSORED = ("This profile has no Sponsored ads on Amazon: it is an Amazon DSP account. Refresh the Amazon Ads "
                 "accounts on the venxr dashboard and switch on its DSP advertisers, then ask again.")
DSP_PAGE = 100
_ENTITY: dict[tuple[str, str], str] = {}          # (region base, profile id) -> the DSP account (entity) id reports are asked under


def _list_of(body: Any, *keys: str) -> list[dict[str, Any]]:
    """The rows of a DSP list answer, whichever envelope this version of the API uses."""
    if isinstance(body, list):
        return [x for x in body if isinstance(x, dict)]
    if isinstance(body, dict):
        for k in ("response", *keys):
            if isinstance(body.get(k), list):
                return [x for x in body[k] if isinstance(x, dict)]
    return []


async def _dsp_pages(base: str, pid: str, path: str, params: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """Every row of a DSP list (startIndex / count)."""
    out: list[dict[str, Any]] = []
    for n in range(200):
        page = await c.json("GET", f"{base}{path}", headers=_headers(pid), params={**params, "startIndex": n * DSP_PAGE, "count": DSP_PAGE})
        got = _list_of(page, key)
        out += got
        total = page.get("totalResults") if isinstance(page, dict) else None
        if len(got) < DSP_PAGE or (isinstance(total, int) and len(out) >= total):
            break
    return out


async def _dsp_advertisers(base: str, pid: str) -> list[dict[str, Any]]:
    return await _dsp_pages(base, pid, "/dsp/advertisers", {}, "advertisers")


async def _entity(base: str, pid: str) -> str:
    """The DSP account id (Amazon calls it the entity) behind a DSP profile: reports are asked under it."""
    if (base, pid) not in _ENTITY:
        prof = await c.json("GET", f"{base}/v2/profiles/{pid}", headers=_headers(pid))
        eid = str(((prof or {}).get("accountInfo") or {}).get("id") or "")
        if not eid:
            raise ToolError("Amazon didn't say which DSP account this profile belongs to.")
        _ENTITY[(base, pid)] = eid
    return _ENTITY[(base, pid)]


@c.tool()
async def list_profiles(ctx: Context, regions: list[str] | None = None) -> dict[str, Any]:
    """Accounts this login can use: id, name, country, currency, time zone, type and region. type is seller or
    vendor (Sponsored ads) or dsp (an Amazon DSP advertiser; its id is "<profile id>_<advertiser id>")."""
    want = [r for r in (regions or list(REGIONS)) if r in REGIONS]
    out: list[dict[str, Any]] = []
    unauthorized = 0
    seen: set[str] = set()
    for r in want:
        try:
            rows = await c.json("GET", f"{_base(r)}/v2/profiles", headers=_headers())
        except ApiError as e:
            if e.status == 401:
                unauthorized += 1
                continue
            current().notes.append(f"Region {r}: {e}")
            continue
        for p in rows if isinstance(rows, list) else []:
            pid = str(p.get("profileId") or "")
            if not pid or pid in seen:
                continue
            seen.add(pid)
            info = p.get("accountInfo") or {}
            if str(info.get("type") or "").lower() == "agency":        # a DSP account: its advertisers are the accounts
                try:
                    advs = await _dsp_advertisers(_base(r), pid)
                except ApiError as e:
                    if e.status == 401:
                        raise
                    current().notes.append(f"{info.get('name') or pid} ({p.get('countryCode', '')}): its DSP advertisers "
                                           f"couldn't be listed ({short(e)}).")
                    continue
                for a in advs:
                    aid = str(a.get("advertiserId") or "")
                    if not aid or f"{pid}_{aid}" in seen:
                        continue
                    seen.add(f"{pid}_{aid}")
                    out.append({"id": f"{pid}_{aid}", "name": f"{a.get('name') or aid} · DSP ({a.get('country') or p.get('countryCode', '')})",
                                "country": a.get("country") or p.get("countryCode"), "currency": a.get("currency") or p.get("currencyCode"),
                                "timezone": a.get("timezone") or p.get("timezone"), "type": "dsp", "region": r,
                                "marketplace": info.get("marketplaceStringId"), "dsp_account": info.get("name") or pid})
                continue
            out.append({"id": pid, "name": f"{info.get('name') or pid} ({p.get('countryCode', '')})",
                        "country": p.get("countryCode"), "currency": p.get("currencyCode"),
                        "timezone": p.get("timezone"), "type": info.get("type"), "region": r,
                        "marketplace": info.get("marketplaceStringId")})
    if unauthorized == len(want) and want:
        raise ApiError("the Amazon login was refused; reconnect Amazon Ads", 401)
    out = c.only_allowed(out)
    return {"profiles": out, "count": len(out)}


# ----------------------------------------------------------------------------- reports
PRODUCTS = {"SPONSORED_PRODUCTS": "sp", "SPONSORED_BRANDS": "sb", "SPONSORED_DISPLAY": "sd", "SPONSORED_TELEVISION": "st"}
PRODUCT_WORD = {"sp": "sponsored_products", "sb": "sponsored_brands", "sd": "sponsored_display", "st": "sponsored_television",
                "dsp": "dsp"}
# (ad product, level) -> (report type, group by). The ad level is the advertised product (SP, SD) or the ad (SB).
REPORT_TYPE = {("sp", "campaign"): ("spCampaigns", ["campaign"]), ("sp", "adset"): ("spCampaigns", ["adGroup"]),
               ("sp", "ad"): ("spAdvertisedProduct", ["advertiser"]),
               ("sb", "campaign"): ("sbCampaigns", ["campaign"]), ("sb", "adset"): ("sbAdGroup", ["adGroup"]),
               ("sb", "ad"): ("sbAds", ["ads"]),
               ("sd", "campaign"): ("sdCampaigns", ["campaign"]), ("sd", "adset"): ("sdAdGroup", ["adGroup"]),
               ("sd", "ad"): ("sdAdvertisedProduct", ["advertiser"]),
               ("st", "campaign"): ("stCampaigns", ["campaign"]), ("st", "adset"): ("stCampaigns", ["adGroup"])}
RESULTS = {"sp": ("purchases7d", "sales7d"), "sb": ("purchases", "sales"), "sd": ("purchases", "sales"), "st": ("", "")}
AD_COLUMNS = {"sp": ["adId", "advertisedAsin", "advertisedSku"], "sb": ["adId"], "sd": ["adId", "promotedAsin", "promotedSku"]}
KEEP = {"campaignId", "impressions", "clicks", "cost"}          # a report without these isn't worth asking for again


def _columns(kind: str, level: str, by_day: bool) -> list[str]:
    buy, sell = RESULTS[kind]
    cols = ["campaignId", "campaignName", "impressions", "clicks", "cost"] + [x for x in (buy, sell) if x]
    if level != "ad":
        cols.insert(2, "campaignStatus")
    if level in ("adset", "ad"):
        cols[2:2] = ["adGroupId", "adGroupName"]
    if level == "ad":
        cols[4:4] = AD_COLUMNS[kind]
    if by_day:
        cols.insert(0, "date")
    return cols


def _f(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _row(kind: str, profile_id: str, currency: str | None, raw: dict[str, Any]) -> dict[str, Any]:
    buy, sell = RESULTS[kind]
    row: dict[str, Any] = {"account_id": profile_id, "currency": currency, "ad_product": PRODUCT_WORD[kind]}
    if raw.get("date"):
        row["date"] = raw["date"]
    row.update(campaign_id=str(raw.get("campaignId") or ""), campaign_name=raw.get("campaignName"))
    if "campaignStatus" in raw:
        row["campaign_status"] = raw.get("campaignStatus")
    if raw.get("adGroupId") is not None:
        row.update(adset_id=str(raw.get("adGroupId")), adset_name=raw.get("adGroupName"))
    if raw.get("adId") is not None:
        asin = raw.get("advertisedAsin") or raw.get("promotedAsin")
        sku = raw.get("advertisedSku") or raw.get("promotedSku")
        row.update(ad_id=str(raw.get("adId")), ad_name=asin or sku or str(raw.get("adId")))
        if asin:
            row["asin"] = asin
        if sku:
            row["sku"] = sku
    row.update(spend=round(_f(raw.get("cost")), 2), impressions=int(_f(raw.get("impressions"))),
               clicks=int(_f(raw.get("clicks"))))
    if buy:                                       # Sponsored Television reports no purchases here: left out, never zero
        row.update(conversions=round(_f(raw.get(buy)), 2), conversion_value=round(_f(raw.get(sell)), 2))
    return row


async def _download(url: str) -> list[dict[str, Any]]:
    u = urlparse(url)
    local = u.hostname in ("127.0.0.1", "localhost") and any(h in ("127.0.0.1", "localhost") for h in REPORT_HOSTS)
    if not (u.scheme == "https" and any(str(u.hostname or "").endswith(h) for h in REPORT_HOSTS)) and not local:
        raise ToolError("Amazon sent a report link venxr doesn't download from.")
    r = await c.request("GET", url)
    body = r.content
    try:
        body = gzip.decompress(body)
    except OSError:
        pass                                     # some downloads are already plain JSON
    data = json.loads(body.decode("utf-8") or "[]")
    return data if isinstance(data, list) else []


async def _start(base: str, pid: str, rtype: str, group: list[str], product: str, cols: list[str], start_date: str,
                 end_date: str, by_day: bool) -> tuple[str, list[str]]:
    """Ask Amazon for a v3 report: (report id, the columns it was asked with). A column this report type doesn't have
    is dropped and the report asked once more, so one renamed metric never costs the whole report."""
    notes: list[str] = []
    for attempt in (1, 2):
        body = {"name": f"venxr {rtype} {start_date}..{end_date}", "startDate": start_date, "endDate": end_date,
                "configuration": {"adProduct": product, "groupBy": group, "columns": cols, "reportTypeId": rtype,
                                  "timeUnit": "DAILY" if by_day else "SUMMARY", "format": "GZIP_JSON"}}
        try:
            r = await c.request("POST", f"{base}/reporting/reports", ok=(425,),
                                headers=_headers(pid, "application/vnd.createasyncreportrequest.v3+json"), json=body)
        except ApiError as e:
            said = str(e)
            if "invalid advertiser" in said.lower():
                raise ToolError(NOT_SPONSORED) from None
            head = re.split(r"allowed values", said, flags=re.I)[0]
            bad = [x for x in cols if x not in KEEP and re.search(rf"(?<![A-Za-z0-9]){re.escape(x)}(?![A-Za-z0-9])", head)]
            if e.status == 400 and bad and attempt == 1:
                cols = [x for x in cols if x not in bad]
                notes.append(f"Amazon doesn't give {', '.join(bad)} in this report; read without.")
                continue
            raise
        data = r.json() if r.content else {}
        rid = str(data.get("reportId") or "")
        if r.status_code == 425:                  # the same report was asked for already: use that one
            m = re.search(r"([0-9a-fA-F-]{36})", str(data.get("detail") or data))
            rid = m.group(1) if m else ""
        if not rid:
            raise ToolError("Amazon didn't start the report.")
        current().notes.extend(notes)
        return rid, cols
    raise ToolError("Amazon didn't start the report.")


async def _poll(get, done, wait_s: float, ref: str) -> dict[str, Any]:
    """Ask `get()` for a report's state until it is ready (then `done(state)` gives the answer), it failed, or the
    wait is over ({status: "running", report_ref} to collect later)."""
    end = min(current().left() - 10, max(0.0, wait_s))
    t0 = asyncio.get_running_loop().time()
    while True:
        rep = await get()
        st = str(rep.get("status") or "").upper()
        if st in ("COMPLETED", "SUCCESS"):
            return await done(rep)
        if st in ("FAILED", "FAILURE", "CANCELLED"):
            why = rep.get("failureReason") or rep.get("statusDetails") or "no reason given"
            raise ToolError(f"Amazon couldn't build this report: {why}.")
        if asyncio.get_running_loop().time() - t0 + POLL_S > end:
            return {"status": "running", "report_ref": ref, "state": st or "PENDING",
                    "note": "Amazon is still building this report. Collect it later with its report_ref."}
        await asyncio.sleep(POLL_S)


async def _wait(base: str, pid: str, rid: str, kind: str, currency: str | None, wait_s: float) -> dict[str, Any]:
    async def get() -> dict[str, Any]:
        return await c.json("GET", f"{base}/reporting/reports/{rid}", headers=_headers(pid))

    async def done(rep: dict[str, Any]) -> dict[str, Any]:
        rows = [_row(kind, pid, currency, x) for x in await _download(str(rep.get("url") or ""))]
        return c.rows_out(rows, status="done", report_ref=f"{kind}:{rid}", account_id=pid, currency=currency)
    return await _poll(get, done, wait_s, f"{kind}:{rid}")


# ---- Amazon DSP reports (the DSP report API: asked under the DSP account, for one advertiser)
DSP_DIMS = {"campaign": ["ORDER"], "adset": ["ORDER", "LINE_ITEM"], "ad": ["ORDER", "LINE_ITEM", "CREATIVE"]}
DSP_BASE = ["impressions", "clickThroughs", "totalCost"]
DSP_SALES = ["totalPurchases14d", "totalSales14d"]
DSP_CREATE, DSP_GET = "application/vnd.dspcreatereports.v3+json", "application/vnd.dspgetreports.v3+json"


def _dsp_headers(accept: str) -> dict[str, str]:
    h = _headers()
    h.update({"Accept": accept, "Content-Type": "application/json"})
    return h


def _dsp_day(v: Any) -> str | None:
    """A DSP report's day: Amazon sends it as milliseconds since 1970 or as text."""
    s = str(v or "").strip()
    if re.fullmatch(r"\d{11,14}", s):
        return datetime.fromtimestamp(int(s) / 1000, tz=timezone.utc).date().isoformat()
    if re.fullmatch(r"\d{8}", s):
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s[:10] or None


def _dsp_row(account_id: str, adv: str, currency: str | None, raw: dict[str, Any]) -> dict[str, Any] | None:
    if raw.get("advertiserId") is not None and str(raw["advertiserId"]) != adv:
        return None                               # the report is asked for one advertiser; another's row is never shown
    row: dict[str, Any] = {"account_id": account_id, "currency": raw.get("orderCurrency") or currency, "ad_product": "dsp"}
    day = _dsp_day(raw.get("date"))
    if day:
        row["date"] = day
    row.update(campaign_id=str(raw.get("orderId") or ""), campaign_name=raw.get("orderName"))
    if raw.get("lineItemId") is not None:
        row.update(adset_id=str(raw.get("lineItemId")), adset_name=raw.get("lineItemName"))
    cid = raw.get("creativeID") if raw.get("creativeID") is not None else raw.get("creativeId")
    if cid is not None:
        row.update(ad_id=str(cid), ad_name=raw.get("creativeName") or str(cid))
    row.update(spend=round(_f(raw.get("totalCost")), 2), impressions=int(_f(raw.get("impressions"))),
               clicks=int(_f(raw.get("clickThroughs"))))
    if "totalPurchases14d" in raw or "totalSales14d" in raw:
        row.update(conversions=round(_f(raw.get("totalPurchases14d")), 2), conversion_value=round(_f(raw.get("totalSales14d")), 2))
    return row


async def _dsp_start(base: str, pid: str, adv: str, level: str, start_date: str, end_date: str, by_day: bool) -> str:
    eid = await _entity(base, pid)
    body = {"type": "CAMPAIGN", "format": "JSON", "startDate": start_date, "endDate": end_date,
            "dimensions": DSP_DIMS[level], "metrics": DSP_BASE + DSP_SALES,
            "timeUnit": "DAILY" if by_day else "SUMMARY", "advertiserIds": [adv]}
    try:
        data = await c.json("POST", f"{base}/accounts/{eid}/dsp/reports", headers=_dsp_headers(DSP_CREATE), json=body)
    except ApiError as first:
        if first.status != 400:
            raise
        # a metric this account's reports don't have: the delivery numbers alone, and the answer says so
        try:
            data = await c.json("POST", f"{base}/accounts/{eid}/dsp/reports", headers=_dsp_headers(DSP_CREATE),
                                json={**body, "metrics": DSP_BASE})
        except ApiError as e:
            if e.status != 400:
                raise
            # refused either way: it isn't the metrics. Amazon's own reason for the full request, with what was
            # asked, so the dates or the split can be changed instead of guessed at
            raise ApiError(f"{first} [asked: {start_date} to {end_date}, {'per day' if by_day else 'totals'}, "
                           f"by {' and '.join(d.lower().replace('_', ' ') for d in DSP_DIMS[level])}]", 400) from None
        current().notes.append("Amazon DSP didn't give purchases and sales for this report; delivery numbers only.")
    rid = str((data or {}).get("reportId") or "")
    if not rid:
        raise ToolError("Amazon DSP didn't start the report.")
    return rid


async def _dsp_wait(base: str, account_id: str, rid: str, currency: str | None, wait_s: float) -> dict[str, Any]:
    pid, adv = _split(account_id)
    eid = await _entity(base, pid)

    async def get() -> dict[str, Any]:
        return await c.json("GET", f"{base}/accounts/{eid}/dsp/reports/{rid}", headers=_dsp_headers(DSP_GET))

    async def done(rep: dict[str, Any]) -> dict[str, Any]:
        raw = await _download(str(rep.get("location") or rep.get("url") or ""))
        rows = [r for r in (_dsp_row(account_id, str(adv), currency, x) for x in raw) if r]
        if len(rows) < len(raw):          # said, so an answer never reads as "no delivery" when rows were left out
            current().notes.append(f"Amazon's report held {len(raw) - len(rows)} row(s) of another advertiser; "
                                   "they aren't shown.")
        elif not raw:
            current().notes.append("Amazon's report came back with no rows: no delivery for this advertiser in "
                                   "these dates. Its orders and line items (setup) show whether any were live.")
        return c.rows_out(rows, status="done", report_ref=f"dsp:{rid}", account_id=account_id, currency=currency)
    return await _poll(get, done, wait_s, f"dsp:{rid}")


def _dates(start_date: str, end_date: str) -> None:
    for d in (start_date, end_date):
        if not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a YYYY-MM-DD date.")
    span = (date.fromisoformat(end_date) - date.fromisoformat(start_date)).days + 1
    if span < 1 or span > MAX_DAYS:
        raise ToolError(f"Amazon reports cover 1 to {MAX_DAYS} days; split longer ranges into months.")


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, profile_id: str, region: str, start_date: str, end_date: str,
                     ad_product: str = "SPONSORED_PRODUCTS", level: str = "campaign", by_day: bool = False,
                     currency: str | None = None, wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
    """Start an Amazon Ads report for one account and wait up to wait_s; up to 31 days per report.
    A seller or vendor profile: ad_product SPONSORED_PRODUCTS, SPONSORED_BRANDS, SPONSORED_DISPLAY or
    SPONSORED_TELEVISION; level campaign, adset (ad group) or ad (the advertised product; Brands: the ad).
    An Amazon DSP advertiser ("<profile id>_<advertiser id>"): ad_product DSP; level campaign (order), adset (line
    item) or ad (creative). Rows use venxr's shared names: spend, impressions, clicks, conversions (purchases),
    conversion_value (sales)."""
    acct = c.allow(profile_id)
    pid, adv = _split(acct)
    base = _base(region)
    product = str(ad_product).upper()
    if level not in ("campaign", "adset", "ad"):
        raise ToolError("level must be campaign, adset or ad.")
    _dates(start_date, end_date)
    if adv is not None:
        if product != "DSP":
            raise ToolError("This is an Amazon DSP advertiser: it has no Sponsored ads. Ask with ad_product DSP.")
        rid = await _dsp_start(base, pid, adv, level, start_date, end_date, by_day)
        return await _dsp_wait(base, acct, rid, currency, wait_s)
    if product == "DSP":
        raise ToolError("ad_product DSP is for an Amazon DSP advertiser (an account of type dsp), not a seller or vendor profile.")
    kind = PRODUCTS.get(product)
    if not kind:
        raise ToolError(f"ad_product must be one of {', '.join(PRODUCTS)} (or DSP for a DSP advertiser).")
    if (kind, level) not in REPORT_TYPE:
        raise ToolError("Sponsored Television reports go down to the ad group, not the ad.")
    rtype, group = REPORT_TYPE[(kind, level)]
    rid, _cols = await _start(base, pid, rtype, group, product, _columns(kind, level, by_day), start_date, end_date, by_day)
    return await _wait(base, pid, rid, kind, currency, wait_s)


@c.tool(deadline_arg="deadline")
async def get_report(ctx: Context, profile_id: str, region: str, report_ref: str, currency: str | None = None,
                     wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
    """Wait for a report started with run_report (same account and region) and return its rows when done."""
    acct = c.allow(profile_id)
    pid, adv = _split(acct)
    kind, _, rid = str(report_ref or "").partition(":")
    if not _REPORT.match(rid) or (kind != "dsp" and kind not in RESULTS) or ((kind == "dsp") != (adv is not None)):
        raise ToolError("report_ref isn't one this connector gave out.")
    if kind == "dsp":
        return await _dsp_wait(_base(region), acct, rid, currency, wait_s)
    return await _wait(_base(region), pid, rid, kind, currency, wait_s)


# ---- tables beyond the shared report (sponsored ads): keywords and targets, search terms, products
# table -> ad product -> (report type, group by, columns). Columns keep Amazon's names here and leave in venxr's.
_KW = ["campaignId", "campaignName", "adGroupId", "adGroupName"]
_M7, _M = ["impressions", "clicks", "cost", "purchases7d", "sales7d"], ["impressions", "clicks", "cost", "purchases", "sales"]
TABLES = {
    "keywords": {"sp": ("spTargeting", ["targeting"], _KW + ["keywordId", "keyword", "matchType", "targeting", "keywordBid", "adKeywordStatus"] + _M7),
                 "sb": ("sbTargeting", ["targeting"], _KW + ["keywordId", "keywordText", "matchType", "targetingId", "targetingExpression", "targetingText", "keywordBid"] + _M),
                 "sd": ("sdTargeting", ["targeting"], _KW + ["targetingId", "targetingExpression", "targetingText"] + _M),
                 "st": ("stTargeting", ["targeting"], _KW + ["targetingId", "targetingExpression", "targetingText", "impressions", "clicks", "cost"])},
    "search_terms": {"sp": ("spSearchTerm", ["searchTerm"], _KW + ["keywordId", "keyword", "matchType", "targeting", "searchTerm"] + _M7),
                     "sb": ("sbSearchTerm", ["searchTerm"], _KW + ["keywordId", "keywordText", "matchType", "searchTerm"] + _M)},
    "products": {"sp": ("spAdvertisedProduct", ["advertiser"], _KW + ["adId", "advertisedAsin", "advertisedSku"] + _M7 + ["unitsSoldClicks7d"]),
                 "sd": ("sdAdvertisedProduct", ["advertiser"], _KW + ["adId", "promotedAsin", "promotedSku"] + _M + ["unitsSold"])},
    "purchased_products": {"sp": ("spPurchasedProduct", ["asin"], _KW + ["advertisedAsin", "advertisedSku", "purchasedAsin", "keyword", "matchType", "purchases7d", "sales7d", "unitsSoldClicks7d"]),
                           "sb": ("sbPurchasedProduct", ["purchasedAsin"], _KW + ["purchasedAsin", "productName", "orders14d", "sales14d", "unitsSold14d"])},
}
RENAME = {"campaignId": "campaign_id", "campaignName": "campaign_name", "adGroupId": "adset_id", "adGroupName": "adset_name",
          "keywordId": "keyword_id", "keyword": "keyword", "keywordText": "keyword", "matchType": "match_type",
          "targeting": "target", "targetingId": "target_id", "targetingExpression": "target", "targetingText": "target_text",
          "keywordBid": "bid", "adKeywordStatus": "status", "searchTerm": "search_term", "adId": "ad_id",
          "advertisedAsin": "asin", "promotedAsin": "asin", "advertisedSku": "sku", "promotedSku": "sku",
          "purchasedAsin": "purchased_asin", "productName": "product_name", "impressions": "impressions", "clicks": "clicks",
          "cost": "spend", "purchases7d": "conversions", "purchases": "conversions", "orders14d": "conversions",
          "sales7d": "conversion_value", "sales": "conversion_value", "sales14d": "conversion_value",
          "unitsSoldClicks7d": "units_sold", "unitsSold": "units_sold", "unitsSold14d": "units_sold", "date": "date"}
_IDS = {"campaign_id", "adset_id", "keyword_id", "target_id", "ad_id"}
_TREF = re.compile(r"^t\.([a-z_]+)\.(sp|sb|sd|st)$")


def _table_row(kind: str, pid: str, currency: str | None, raw: dict[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = {"account_id": pid, "currency": currency, "ad_product": PRODUCT_WORD[kind]}
    for k, v in raw.items():
        name = RENAME.get(k)
        if name is None or v is None or (name in row and row[name] not in (None, "")):
            continue
        row[name] = str(v) if name in _IDS else v
    return row


@c.tool(deadline_arg="deadline")
async def run_table(ctx: Context, account_id: str, region: str, table: str, start_date: str | None = None,
                    end_date: str | None = None, ad_product: str = "SPONSORED_PRODUCTS", report_ref: str | None = None,
                    currency: str | None = None, wait_s: float = 45, deadline: float | None = None) -> dict[str, Any]:
    """A sponsored-ads table of one seller or vendor profile, up to 31 days: keywords (keywords and product or
    audience targets, with bids), search_terms (what shoppers typed), products (each advertised product) or
    purchased_products (what was bought after a click). ad_product: SPONSORED_PRODUCTS (default), SPONSORED_BRANDS,
    SPONSORED_DISPLAY or SPONSORED_TELEVISION, where the table exists for it. Amazon builds it in the background:
    when it isn't ready in time the answer is {status: "running", report_ref}; call again with that report_ref."""
    acct = c.allow(account_id)
    pid, adv = _split(acct)
    base = _base(region)
    if adv is not None:
        raise ToolError("These tables are for Sponsored ads; an Amazon DSP advertiser has none. Its report goes down to the creative.")
    if table not in TABLES:
        raise ToolError(f"table must be one of {', '.join(TABLES)}.")
    kind = PRODUCTS.get(str(ad_product).upper())
    if kind not in TABLES[table]:
        have = ", ".join(p for p, k in PRODUCTS.items() if k in TABLES[table])
        raise ToolError(f"The {table.replace('_', ' ')} table exists for {have}.")
    if report_ref:
        head, _, rid = str(report_ref).partition(":")
        m = _TREF.match(head)
        if not m or not _REPORT.match(rid) or m.group(1) != table or m.group(2) != kind:
            raise ToolError("report_ref isn't one this table gave out.")
    else:
        if not start_date or not end_date:
            raise ToolError("Pass start_date and end_date (YYYY-MM-DD).")
        _dates(start_date, end_date)
        rtype, group, cols = TABLES[table][kind]
        rid, _cols = await _start(base, pid, rtype, group, str(ad_product).upper(), list(cols), start_date, end_date, False)
    ref = f"t.{table}.{kind}:{rid}"

    async def get() -> dict[str, Any]:
        return await c.json("GET", f"{base}/reporting/reports/{rid}", headers=_headers(pid))

    async def done(rep: dict[str, Any]) -> dict[str, Any]:
        rows = [_table_row(kind, pid, currency, x) for x in await _download(str(rep.get("url") or ""))]
        return c.rows_out(rows, status="done", report_ref=ref, account_id=pid, currency=currency)
    return await _poll(get, done, wait_s, ref)


# ----------------------------------------------------------------------------- portfolios
PORTFOLIO_TYPE = "application/vnd.spPortfolio.v3+json"
EVERY_STATE = ["ENABLED", "PAUSED", "ARCHIVED"]     # a campaign that spent in the period may be paused or archived by now


@c.tool()
async def list_portfolios(ctx: Context, account_id: str, region: str) -> dict[str, Any]:
    """The portfolios of one seller or vendor profile, and which campaign sits in which (Sponsored Products, Brands
    and Display). A portfolio is a set of campaigns that may share a budget cap; a campaign need not be in one, and
    those campaigns are left out of `campaigns`. `ad_products` are the ad products that have a campaign in a portfolio.
    `unread` names an ad product whose campaigns couldn't be listed in full (the answer is then a part). An Amazon DSP
    advertiser has no portfolios."""
    acct = c.allow(account_id)
    pid, adv = _split(acct)
    base = _base(region)
    if adv is not None:
        raise ToolError("Portfolios are for Sponsored ads; an Amazon DSP advertiser has none.")
    campaigns: dict[str, str] = {}
    products: list[str] = []
    failed: list[str] = []
    for product, kind in PRODUCTS.items():
        if product not in LISTS_FOR:
            continue
        try:
            pages = 0
            async for page in _pages(base, pid, kind, "campaign", EVERY_STATE, {}, False):
                pages += 1
                for r in page:
                    if r.get("portfolioId") and r.get("campaignId"):
                        campaigns[str(r["campaignId"])] = str(r["portfolioId"])
                        if product not in products:
                            products.append(product)
            if pages >= 500:                        # the list stopped at its page limit: a part
                failed.append(f"{product.replace('_', ' ').title()}: more campaigns than one read lists")
        except ApiError as e:
            if e.status == 401:
                raise
            failed.append(f"{product.replace('_', ' ').title()}: {e}")
    if len(failed) == len(LISTS_FOR):
        raise ToolError("Amazon's campaign lists couldn't be read: " + "; ".join(failed))
    current().notes.extend(failed)
    names: dict[str, dict[str, Any]] = {}
    try:                                            # the names; a portfolio is still shown by its id when this read fails
        body: dict[str, Any] = {"includeExtendedDataFields": False}
        for _ in range(200):
            page = await c.json("POST", f"{base}/portfolios/list", headers=_headers(pid, PORTFOLIO_TYPE), json=body)
            for r in page.get("portfolios") or []:
                if r.get("portfolioId"):
                    names[str(r["portfolioId"])] = _x(portfolio_id=str(r["portfolioId"]), name=r.get("name"),
                                                      status=S.shared_status(r.get("state"), A_STATUS))
            if not page.get("nextToken"):
                break
            body = {**body, "nextToken": page["nextToken"]}
    except ApiError as e:
        if e.status == 401:
            raise
        current().notes.append(f"Portfolio names couldn't be read ({e}); they are shown by their ids.")
    used = dict.fromkeys(campaigns.values())
    return {"account_id": pid, "campaigns": campaigns, "ad_products": products, **({"unread": failed} if failed else {}),
            "portfolios": [names.get(po) or {"portfolio_id": po} for po in used] + [v for k, v in names.items() if k not in used]}


# ----------------------------------------------------------------------------- live changes (Sponsored Products)
STATUS = {"choice": ["ENABLED", "PAUSED"]}
WRITABLE = {"campaign": {"name": "text", "status": STATUS, "daily_budget": "money"},
            "adset": {"name": "text", "status": STATUS, "default_bid": "money"},
            "ad": {"status": STATUS}}
SP = {"campaign": ("campaigns", "application/vnd.spCampaign.v3+json", "campaignId", "campaignIdFilter"),
      "adset": ("adGroups", "application/vnd.spAdGroup.v3+json", "adGroupId", "adGroupIdFilter"),
      "ad": ("productAds", "application/vnd.spProductAd.v3+json", "adId", "adIdFilter")}


@c.tool()
async def writable_fields(ctx: Context) -> dict[str, Any]:
    """What venxr may change per level. A seller or vendor profile: Sponsored Products (adset = ad group, ad =
    product ad); money is in cents (hundredths of the profile's currency). An Amazon DSP advertiser (`dsp`): orders
    (campaign) and line items (adset) can be paused and resumed; nothing else is changed there."""
    return {"levels": WRITABLE, "money_unit": 100, "ad_product": "SPONSORED_PRODUCTS", "dsp": {"levels": DSP_WRITABLE}}


def _cents(v: Any) -> str:
    return "" if v in (None, "") else str(int(round(_f(v) * 100)))


def _obj(level: str, pid: str, raw: dict[str, Any]) -> dict[str, Any]:
    key = SP[level][2]
    o = {"id": str(raw.get(key)), "account_id": pid, "name": raw.get("name") or raw.get("asin") or raw.get("sku") or "",
         "status": raw.get("state")}
    if level == "campaign":
        o["daily_budget"] = _cents((raw.get("budget") or {}).get("budget"))
    elif level == "adset":
        o.update(default_bid=_cents(raw.get("defaultBid")), campaign_id=str(raw.get("campaignId") or ""))
    else:
        o.update(adset_id=str(raw.get("adGroupId") or ""), campaign_id=str(raw.get("campaignId") or ""))
    return o


def _check_ids(level: str, ids: list[Any]) -> list[str]:
    if level not in WRITABLE:
        raise ToolError("level must be campaign, adset (ad group) or ad (product ad).")
    out = list(dict.fromkeys(str(i).strip() for i in ids or []))
    if not out or len(out) > 200 or any(not _ID.match(i) for i in out):
        raise ToolError("Pass 1 to 200 numeric ids.")
    return out


async def _read(base: str, pid: str, level: str, ids: list[str]) -> dict[str, dict[str, Any]]:
    path, ctype, _key, flt = SP[level]
    body = await c.json("POST", f"{base}/sp/{path}/list", headers=_headers(pid, ctype),
                        json={flt: {"include": ids}, "maxResults": len(ids)})
    return {o["id"]: o for o in (_obj(level, pid, x) for x in body.get(path) or [])}


# ---- Amazon DSP objects, on Amazon Ads API v1. What the older DSP API called an order is a campaign there and a line
# item an ad group; the ids are the same. The advertiser is named in its own header (no profile scope), so only its
# own objects ever answer. Only pause and resume are written.
DSP_WRITABLE = {"campaign": {"status": STATUS}, "adset": {"status": STATUS}}
V1 = "/adsApi/v1"
# level -> (resource, id field, id filter, key of one object in an update answer, objects Amazon takes per update call)
V1_OBJ = {"campaign": ("campaigns", "campaignId", "campaignIdFilter", "campaign", 5),
          "adset": ("adGroups", "adGroupId", "adGroupIdFilter", "adGroup", 20)}
V1_PAGE = 100                   # Amazon's most per page
V1_IDS = 100                    # ids per query: ad groups asked by campaign take at most 100
V1_STATES = ("ENABLED", "PAUSED", "ARCHIVED")


def _v1_headers(adv: str) -> dict[str, str]:
    call = current()
    cid = call.header("x-client-id")
    if not cid:
        raise ToolError("Amazon Ads client id is missing (X-Client-Id).")
    return {"Authorization": f"Bearer {call.token}", "Amazon-Ads-ClientId": cid, "Amazon-Ads-AccountId": adv,
            "Content-Type": "application/json", "Accept": "application/json"}


async def _v1_query(base: str, adv: str, level: str, *, ids: list[str] | None = None,
                    campaign_ids: list[str] | None = None, states: tuple[str, ...] | list[str] = V1_STATES) -> list[dict[str, Any]]:
    """The advertiser's campaigns or ad groups: every page (nextToken), the ids asked in chunks of Amazon's limit.
    The state filter is applied by Amazon, so what isn't wanted is never sent."""
    res, _key, flt = V1_OBJ[level][:3]
    if not states:
        return []
    by = [(flt, ids)] if ids else [("campaignIdFilter", campaign_ids)] if campaign_ids else []
    filters = [{name: {"include": vals[k:k + V1_IDS]}} for name, vals in by for k in range(0, len(vals), V1_IDS)] or [{}]
    out: list[dict[str, Any]] = []
    for f in filters:
        token = None
        for _ in range(500):
            body = {"adProductFilter": {"include": ["AMAZON_DSP"]}, "stateFilter": {"include": list(states)},
                    "maxResults": V1_PAGE, **f, **({"nextToken": token} if token else {})}
            page = await c.json("POST", f"{base}{V1}/query/{res}", headers=_v1_headers(adv), json=body)
            page = page if isinstance(page, dict) else {}
            out += [x for x in page.get(res) or [] if isinstance(x, dict)]
            token = page.get("nextToken")
            if not token:
                break
        else:                                 # never a part of the list passed off as all of it
            raise ToolError("Amazon kept sending more pages than this read takes. Ask for fewer campaigns at a time.")
    return out


def _dsp_delivery(raw: dict[str, Any]) -> str | None:
    st = raw.get("status")
    d = st.get("deliveryStatus") if isinstance(st, dict) else None
    return str(d).upper() if d else None


def _dsp_obj(level: str, account_id: str, raw: dict[str, Any]) -> dict[str, Any]:
    o = {"id": str(raw.get(V1_OBJ[level][1])), "account_id": account_id, "name": raw.get("name") or "",
         "status": str(raw.get("state") or "").upper(), "delivery": _dsp_delivery(raw)}
    if level == "adset":
        o["campaign_id"] = str(raw.get("campaignId") or "")
    return o


async def _dsp_read(base: str, adv: str, level: str, ids: list[str]) -> dict[str, dict[str, Any]]:
    """The asked campaigns or ad groups of THIS advertiser (Amazon answers for the advertiser in the header only)."""
    key = V1_OBJ[level][1]
    rows = await _v1_query(base, adv, level, ids=ids)
    return {str(r.get(key)): r for r in rows if str(r.get(key)) in ids}


async def _dsp_update(base: str, adv: str, level: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if level not in DSP_WRITABLE:
        raise ToolError("On an Amazon DSP advertiser, level must be campaign (order) or adset (line item).")
    now = await _dsp_read(base, adv, level, _check_ids(level, [i.get("id") for i in items]))
    res, key, _flt, one, batch = V1_OBJ[level]
    out: list[dict[str, Any] | None] = [None] * len(items)
    send: list[tuple[int, dict[str, Any]]] = []          # (item index, what Amazon is sent): only the id and the new state
    for n, it in enumerate(items):
        oid, params = str(it.get("id")), dict(it.get("params") or {})
        bad = sorted(set(params) - set(DSP_WRITABLE[level]))
        want = str(params.get("status") or "").upper()
        if bad or oid not in now or want not in ("ENABLED", "PAUSED"):
            why = (f"can't change {', '.join(bad)} on Amazon DSP (only pause and resume)" if bad else
                   "not found in this advertiser" if oid not in now else "status must be ENABLED or PAUSED")
            out[n] = {"id": oid, "ok": False, "error": why}
        else:
            send.append((n, {key: oid, "state": want}))
    for k in range(0, len(send), batch):
        part = send[k:k + batch]
        try:
            ans = await c.json("POST", f"{base}{V1}/update/{res}", headers=_v1_headers(adv),
                               json={res: [b for _, b in part]}, retries=1)
            ans = ans if isinstance(ans, dict) else {}

            def at(x: dict[str, Any]) -> int | None:     # the item Amazon means; None if it didn't say
                try:
                    i = int(x.get("index"))
                except (TypeError, ValueError):
                    return None
                return part[i][0] if 0 <= i < len(part) else None
            for ok in ans.get("success") or []:
                if (n := at(ok)) is not None and isinstance(ok.get(one), dict):
                    out[n] = {"id": str(items[n].get("id")), "ok": True}
            for e in ans.get("error") or []:
                if (n := at(e)) is not None:
                    why = "; ".join(str(x.get("message") or x.get("code") or x)[:160] for x in e.get("errors") or [])
                    out[n] = {"id": str(items[n].get("id")), "ok": False, "error": why or "refused"}
        except (ApiError, ToolError) as e:
            for n, _ in part:
                if out[n] is None:
                    out[n] = {"id": str(items[n].get("id")), "ok": False, "error": short(e)}
        except TimeoutError:                  # the call's time ran out: what was already answered is kept
            for n, _ in send[k + batch:]:
                out[n] = {"id": str(items[n].get("id")), "ok": False, "error": "not sent: this change ran out of time"}
            for n, _ in part:
                if out[n] is None:
                    out[n] = {"id": str(items[n].get("id")), "ok": False, "error": "Amazon didn't answer in time", "unknown": True}
            break
        for n, _ in part:
            if out[n] is None:
                out[n] = {"id": str(items[n].get("id")), "ok": False, "error": "Amazon didn't say", "unknown": True}
    return [x for x in out if x is not None]


@c.tool()
async def get_objects(ctx: Context, account_id: str, level: str, ids: list[str], region: str) -> dict[str, Any]:
    """Objects as they are now. A seller or vendor profile: Sponsored Products campaigns, ad groups (level adset)
    or product ads (level ad). An Amazon DSP advertiser: orders (level campaign) or line items (level adset)."""
    acct = c.allow(account_id)
    pid, adv = _split(acct)
    if adv is not None:
        if level not in DSP_WRITABLE:
            raise ToolError("On an Amazon DSP advertiser, level must be campaign (order) or adset (line item).")
        want = _check_ids(level, ids)
        got = {i: _dsp_obj(level, acct, r) for i, r in (await _dsp_read(_base(region), adv, level, want)).items()}
        return {"objects": [got[i] for i in want if i in got],
                "errors": {i: {"message": "not found in this advertiser"} for i in want if i not in got}}
    want = _check_ids(level, ids)
    got = await _read(_base(region), pid, level, want)
    return {"objects": [got[i] for i in want if i in got],
            "errors": {i: {"message": "not found in this profile"} for i in want if i not in got}}


LIST_STATES = ("ENABLED", "PAUSED", "ARCHIVED")
SP_PARENT = {"adset": ("campaignIdFilter", "campaignId"), "ad": ("adGroupIdFilter", "adGroupId")}


@c.tool()
async def list_objects(ctx: Context, account_id: str, region: str, level: str, parent_id: str | None = None,
                       statuses: list[str] | None = None, after: str | None = None, limit: int = 100) -> dict[str, Any]:
    """One level of an account, one page at a time. A seller or vendor profile: Sponsored Products campaigns, ad
    groups (level adset; parent_id: a campaign) or product ads (level ad; parent_id: an ad group). An Amazon DSP
    advertiser: orders (level campaign) or line items (level adset; parent_id: an order). Each item: id, name, status
    (ENABLED, PAUSED, ARCHIVED) and parent_id. statuses keeps only those (default ENABLED and PAUSED). Pass
    next_after back as after."""
    acct = c.allow(account_id)
    pid, adv = _split(acct)
    states = [str(v).upper() for v in statuses or ["ENABLED", "PAUSED"]]
    if any(v not in LIST_STATES for v in states):
        raise ToolError(f"statuses are among {', '.join(LIST_STATES)}.")
    if parent_id is not None and (level == "campaign" or not _ID.match(str(parent_id))):
        raise ToolError("parent_id is the numeric id of the level above (none for campaigns).")
    n = max(1, min(int(limit), 100))
    if adv is not None:
        if level not in V1_OBJ:
            raise ToolError("On an Amazon DSP advertiser, level must be campaign (order) or adset (line item).")
        res, key = V1_OBJ[level][:2]
        body = {"adProductFilter": {"include": ["AMAZON_DSP"]}, "stateFilter": {"include": states}, "maxResults": n,
                **({"campaignIdFilter": {"include": [str(parent_id)]}} if parent_id else {}),
                **({"nextToken": after} if after else {})}
        page = await c.json("POST", f"{_base(region)}{V1}/query/{res}", headers=_v1_headers(adv), json=body)
        page = page if isinstance(page, dict) else {}
        items = [{"id": str(r.get(key)), "name": r.get("name") or "", "status": str(r.get("state") or "").upper(),
                  "parent_id": str(r.get("campaignId") or "") or None if level == "adset" else None}
                 for r in page.get(res) or [] if isinstance(r, dict)]
        return {"account_id": acct, "level": level, "items": items, "next_after": page.get("nextToken") or None}
    if level not in SP:
        raise ToolError("level must be campaign, adset (ad group) or ad (product ad).")
    path, ctype, key, _flt = SP[level]
    body = {"stateFilter": {"include": states}, "maxResults": n,
            **({SP_PARENT[level][0]: {"include": [str(parent_id)]}} if parent_id else {}),
            **({"nextToken": after} if after else {})}
    page = await c.json("POST", f"{_base(region)}/sp/{path}/list", headers=_headers(pid, ctype), json=body)
    items = [{"id": str(r.get(key)), "name": r.get("name") or r.get("asin") or r.get("sku") or "",
              "status": str(r.get("state") or "").upper(),
              "parent_id": str(r.get(SP_PARENT[level][1]) or "") or None if level in SP_PARENT else None}
             for r in page.get(path) or []]
    return {"account_id": acct, "level": level, "items": items, "next_after": page.get("nextToken") or None}


# What Amazon Ads is for venxr (kit/describe.py). Its accounts are of two kinds with their own levels, so describe
# answers for the account it is given: a seller or vendor profile (Sponsored Products), or a DSP advertiser.
_LIST = {"inputs": {"account": "account_id", "level": "level", "parent": "parent_id", "statuses": "statuses",
                    "cursor": "after"},
         "list_tool": "list_objects", "items": "items", "status": "status", "active": ["ENABLED"]}
_PAGING = {"cursor_out": "next_after", "cursor_in": "after"}
DESCRIBE_SPONSORED = D.describe_answer(
    label="Amazon Ads", color="#ff9900", money="minor", paging=_PAGING, **_LIST,
    levels=[{"key": "campaign", "label": "Campaign", "parent": None},
            {"key": "adset", "label": "Ad group", "parent": "campaign", "parent_field": "parent_id"},
            {"key": "ad", "label": "Ad", "parent": "adset", "parent_field": "parent_id"}])
DESCRIBE_DSP = D.describe_answer(
    label="Amazon Ads", color="#ff9900", money="minor", paging=_PAGING, **_LIST,
    levels=[{"key": "campaign", "label": "Order", "parent": None},
            {"key": "adset", "label": "Line item", "parent": "campaign", "parent_field": "parent_id"}])


@c.tool()
async def describe(ctx: Context, account_id: str | None = None, region: str | None = None) -> dict[str, Any]:
    """What this platform is for venxr: its name, levels (top first, with their parents), how money amounts are
    given, how listing tools page, and which tool lists objects and how to call it. Give account_id for that
    account's own levels: a DSP advertiser has orders and line items, a seller or vendor profile campaigns, ad
    groups and ads (the answer without an account)."""
    if account_id and _split(c.allow(account_id))[1] is not None:
        return DESCRIBE_DSP
    return DESCRIBE_SPONSORED


@c.write_tool()
async def update_objects(ctx: Context, account_id: str, level: str, items: list[dict[str, Any]],
                         region: str) -> dict[str, Any]:
    """Change objects: items = [{id, params: {field: value}}] with fields from writable_fields. A seller or vendor
    profile: Sponsored Products campaigns, ad groups or product ads (money in cents), sent as one batch. An Amazon
    DSP advertiser: pause or resume orders (campaign) and line items (adset), {status: PAUSED | ENABLED}. Each item
    succeeds or fails on its own."""
    acct = c.allow(account_id)
    pid, adv = _split(acct)
    base = _base(region)
    items = list(items or [])[:50]
    if adv is not None:
        return {"account_id": acct, "level": level, "results": await _dsp_update(base, adv, level, items)}
    ids = _check_ids(level, [i.get("id") for i in items])
    now = await _read(base, pid, level, ids)
    path, ctype, key, _ = SP[level]
    results: list[dict[str, Any] | None] = [None] * len(items)
    send: list[tuple[int, dict[str, Any]]] = []          # (item index, body)
    for n, it in enumerate(items):
        oid, params = str(it.get("id")), dict(it.get("params") or {})
        bad = sorted(set(params) - set(WRITABLE[level]))
        if bad or oid not in now:
            results[n] = {"id": oid, "ok": False,
                          "error": f"can't change {', '.join(bad)}" if bad else "not found in this profile"}
            continue
        body: dict[str, Any] = {key: oid}
        try:
            if params.get("name") is not None:
                body["name"] = str(params["name"])
            if params.get("status") is not None:
                body["state"] = str(params["status"]).upper()
            if params.get("daily_budget") is not None:
                body["budget"] = {"budget": round(int(params["daily_budget"]) / 100, 2), "budgetType": "DAILY"}
            if params.get("default_bid") is not None:
                body["defaultBid"] = round(int(params["default_bid"]) / 100, 2)
        except (TypeError, ValueError) as e:
            results[n] = {"id": oid, "ok": False, "error": short(e)}
            continue
        send.append((n, body))
    if send:
        try:
            res = await c.json("PUT", f"{base}/sp/{path}", headers=_headers(pid, ctype),
                               json={path: [b for _, b in send]}, retries=1)
            part = res.get(path) or {}
            def at(x: dict[str, Any]) -> int | None:     # the item Amazon means; None if it didn't say
                try:
                    i = int(x.get("index"))
                except (TypeError, ValueError):
                    return None
                return send[i][0] if 0 <= i < len(send) else None
            for s in part.get("success") or []:
                n = at(s)
                if n is None:
                    continue
                results[n] = {"id": str(items[n].get("id")), "ok": True}
            for e in part.get("error") or []:
                n = at(e)
                if n is None:
                    continue
                why = "; ".join(str(x.get("errorType") or x.get("message") or x)[:120] for x in e.get("errors") or [])
                results[n] = {"id": str(items[n].get("id")), "ok": False, "error": why or "refused"}
        except (ApiError, ToolError) as e:
            for n, _ in send:
                if results[n] is None:
                    results[n] = {"id": str(items[n].get("id")), "ok": False, "error": short(e)}
        for n, _ in send:
            if results[n] is None:
                results[n] = {"id": str(items[n].get("id")), "ok": False, "error": "Amazon didn't say",
                              "unknown": True}
    return {"account_id": pid, "level": level, "results": results}


# ----------------------------------------------------------------------------- setup for QC (kit/setup.py)
LABELS = {"campaign": "Campaign", "adset": "Ad group", "ad": "Ad"}
A_STATE = {"ACTIVE": "ENABLED", "PAUSED": "PAUSED", "REMOVED": "ARCHIVED"}
A_STATUS = {"ENABLING": "ACTIVE", "USER_DELETED": "REMOVED", "PENDING": "DRAFT", "PROPOSED": "DRAFT"}
# ad product -> level -> (path, media type, list key); SP v3 and SB v4 are POST .../list with filters and nextToken,
# SD is GET .../extended with startIndex/count
LISTS = {"sp": {"campaign": ("/sp/campaigns/list", "application/vnd.spCampaign.v3+json", "campaigns"),
                "adset": ("/sp/adGroups/list", "application/vnd.spAdGroup.v3+json", "adGroups"),
                "ad": ("/sp/productAds/list", "application/vnd.spProductAd.v3+json", "productAds")},
         "sb": {"campaign": ("/sb/v4/campaigns/list", "application/vnd.sbcampaignresource.v4+json", "campaigns"),
                "adset": ("/sb/v4/adGroups/list", "application/vnd.sbadgroupresource.v4+json", "adGroups"),
                "ad": ("/sb/v4/ads/list", "application/vnd.sbadresource.v4+json", "ads")},
         "sd": {"campaign": ("/sd/campaigns/extended", "", ""), "adset": ("/sd/adGroups/extended", "", ""),
                "ad": ("/sd/productAds/extended", "", "")}}
SD_PAGE = 100
LISTS_FOR = {"SPONSORED_PRODUCTS", "SPONSORED_BRANDS", "SPONSORED_DISPLAY"}
DSP_LABELS = {"campaign": "Order", "adset": "Line item", "ad": "Creative"}


def _ymd(v: Any) -> str | None:
    s = str(v or "").strip()
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if re.match(r"^\d{8}$", s) else (s[:10] or None)


def _review(serving: str) -> str | None:
    """Amazon's moderation shows in the serving status: AD_POLICING_PENDING_REVIEW, AD_POLICING_SUSPENDED, ..."""
    s = serving.upper()
    if "PENDING_REVIEW" in s or "MODERATION_PENDING" in s:
        return "PENDING"
    if "POLICING_SUSPENDED" in s or "REJECTED" in s:
        return "REJECTED"
    return "APPROVED" if s in ("AD_STATUS_LIVE", "AD_ELIGIBLE", "ELIGIBLE", "RUNNING", "AD_RUNNING") else None


def _serving(raw: dict[str, Any]) -> str:
    return str((raw.get("extendedData") or {}).get("servingStatus") or raw.get("servingStatus") or "").upper()


def _set_ids(vals: list[str] | None, what: str) -> list[str]:
    out = [str(v).strip() for v in vals or []]
    if any(not _ID.match(v) for v in out):
        raise ToolError(f"{what}: numeric ids only.")
    return out


async def _pages(base: str, pid: str, kind: str, level: str, states: list[str],
                 ids: dict[str, list[str]], extended: bool = True) -> AsyncIterator[list[dict[str, Any]]]:
    """Each page of one list call, filtered by state and ids on Amazon's side. `extended`: also the serving status and
    dates (Amazon counts such a call five times against its rate limit: leave it out when only ids are needed)."""
    path, ctype, key = LISTS[kind][level]
    if kind == "sd":
        params: dict[str, Any] = {"stateFilter": ",".join(s.lower() for s in states), "count": SD_PAGE,
                                  **{f: ",".join(v) for f, v in ids.items() if v}}
        for n in range(500):
            page = await c.json("GET", f"{base}{path}", headers=_headers(pid), params={**params, "startIndex": n * SD_PAGE})
            got = page if isinstance(page, list) else []
            yield got
            if len(got) < SD_PAGE:
                return
        return
    body: dict[str, Any] = {"stateFilter": {"include": states}, "includeExtendedDataFields": extended,
                            **{f: {"include": v} for f, v in ids.items() if v}}
    for _ in range(500):
        page = await c.json("POST", f"{base}{path}", headers=_headers(pid, ctype), json=body)
        yield page.get(key) or []
        if not page.get("nextToken"):
            return
        body = {**body, "nextToken": page["nextToken"]}
    S.cut(key, 500 * 100)


async def _all(*a: Any) -> list[dict[str, Any]]:
    return [r async for page in _pages(*a) for r in page]


def _x(**kw: Any) -> dict[str, Any]:
    return {k: v for k, v in kw.items() if v not in (None, "", [])}


def _campaign(r: dict[str, Any], product: str) -> dict[str, Any]:
    bud, bid = r.get("budget"), r.get("dynamicBidding") or r.get("bidding") or {}
    amount, btype = (bud.get("budget"), bud.get("budgetType")) if isinstance(bud, dict) else (bud, r.get("budgetType"))
    btype = str(btype or "DAILY").upper()
    strategy = bid.get("strategy") or bid.get("bidOptimizationStrategy") or (
        ("AUTO" if bid.get("bidOptimization") else "MANUAL") if "bidOptimization" in bid else None)
    return S.obj("campaign", id=r.get("campaignId"), name=r.get("name"),
                 status=S.shared_status(r.get("state"), A_STATUS), delivery=_serving(r) or None,
                 objective=r.get("goal"), bid_strategy=strategy, daily_budget=amount if btype == "DAILY" else None,
                 lifetime_budget=amount if btype == "LIFETIME" else None, start=_ymd(r.get("startDate")),
                 end=_ymd(r.get("endDate")),
                 extra=_x(ad_product=product, targeting_type=r.get("targetingType"), tactic=r.get("tactic"),
                          cost_type=r.get("costType"), portfolio_id=str(r.get("portfolioId") or "")))


def _ad(r: dict[str, Any], kind: str, product: str, camp_id: str) -> dict[str, Any]:
    cr, lp = r.get("creative") or {}, r.get("landingPage") or {}
    serving = _serving(r)
    return S.obj("ad", id=r.get("adId"), name=r.get("name") or r.get("asin") or r.get("sku"), campaign_id=camp_id,
                 adset_id=r.get("adGroupId"), status=S.shared_status(r.get("state"), A_STATUS),
                 delivery=serving or None, review_status=_review(serving),
                 format=str(cr.get("type") or ("" if kind == "sb" else "product_ad")).lower() or None,
                 headline=cr.get("headline") or r.get("customText"), link_url=lp.get("url") or r.get("landingPageURL"),
                 extra=_x(ad_product=product, asin=r.get("asin"), sku=r.get("sku"),
                          asins=cr.get("asins") or lp.get("asins"), brand_name=cr.get("brandName"),
                          landing_page_type=lp.get("type") or r.get("landingPageType")))


def _dt(v: Any) -> str | None:
    return str(v)[:10] if v else None


def _dsp_budget(raw: dict[str, Any], period: str) -> tuple[float | None, str | None]:
    """(amount, currency) of the budget Amazon gives for this period (DAILY or LIFETIME) on a campaign or ad group."""
    for b in raw.get("budgets") or []:
        m = (((b or {}).get("budgetValue") or {}).get("monetaryBudgetValue") or {}).get("monetaryBudget") or {}
        if str(b.get("recurrenceTimePeriod") or "").upper() == period and m.get("value") is not None:
            return _f(m.get("value")), m.get("currencyCode")
    return None, None


def _dsp_flights(raw: dict[str, Any]) -> tuple[float | None, str | None, str | None, str | None]:
    """(what the flights add up to, currency, first start, last end) of a DSP campaign: its budget and dates live on its flights."""
    total, cur, starts, ends = 0.0, None, [], []
    for fl in raw.get("flights") or []:
        m = ((((fl or {}).get("budget") or {}).get("budgetValue") or {}).get("monetaryBudgetValue") or {}).get("monetaryBudget") or {}
        if m.get("value") is not None:
            total += _f(m.get("value"))
            cur = cur or m.get("currencyCode")
        starts.append(_dt(fl.get("startDateTime")))
        ends.append(_dt(fl.get("endDateTime")))
    starts, ends = [x for x in starts if x], [x for x in ends if x]
    return (total if cur else None), cur, min(starts) if starts else None, max(ends) if ends else None


async def _dsp_setup(base: str, acct: str, adv: str, lv: list[str], want: set[str], cids: list[str],
                     gids: list[str]) -> dict[str, Any]:
    """An Amazon DSP advertiser's orders (campaign) and line items (adset) in the shared setup shape. Creatives
    aren't read here."""
    states = [A_STATE[x] for x in sorted(want) if x in A_STATE]          # Amazon filters by state itself; it has no drafts here
    camps: dict[str, dict[str, Any]] = {}
    currency = None
    for o in await _v1_query(base, adv, "campaign", ids=cids, states=states):
        opt = o.get("optimizations") or {}
        goal, bids = opt.get("goalSettings") or {}, opt.get("bidSettings") or {}
        life, cur = _dsp_budget(o, "LIFETIME")
        daily, cur2 = _dsp_budget(o, "DAILY")
        flights, cur3, first, last = _dsp_flights(o)
        currency = currency or cur or cur2 or cur3 or goal.get("currencyCode")
        camps[str(o.get("campaignId"))] = S.obj(
            "campaign", id=o.get("campaignId"), name=o.get("name"), status=S.shared_status(o.get("state"), A_STATUS),
            delivery=_dsp_delivery(o), objective=goal.get("goal"), bid_strategy=bids.get("bidStrategy"),
            lifetime_budget=life if life is not None else flights, daily_budget=daily,
            start=_dt(o.get("startDateTime")) or first, end=_dt(o.get("endDateTime")) or last,
            extra=_x(ad_product="DSP", goal_kpi=goal.get("kpi"), external_id=o.get("purchaseOrderNumber")))
    groups: list[dict[str, Any]] = []
    if camps and ("adset" in lv or "ad" in lv):
        lines = await _v1_query(base, adv, "adset", ids=gids, campaign_ids=None if gids else list(camps), states=states)
        for r in lines:
            cp = camps.get(str(r.get("campaignId")))
            if cp is None:
                continue
            bid = r.get("bid") or {}
            life, _c = _dsp_budget(r, "LIFETIME")
            daily, _c = _dsp_budget(r, "DAILY")
            groups.append(S.obj("adset", id=r.get("adGroupId"), name=r.get("name"), campaign_id=cp["id"],
                                status=S.shared_status(r.get("state"), A_STATUS), delivery=_dsp_delivery(r),
                                objective=cp.get("objective"), bid_strategy=cp.get("bid_strategy"), bid_amount=bid.get("baseBid"),
                                lifetime_budget=life, daily_budget=daily,
                                start=_dt(r.get("startDateTime")), end=_dt(r.get("endDateTime")),
                                extra=_x(ad_product="DSP", line_item_type=r.get("inventoryType"), max_bid=bid.get("maxAverageBid"))))
    if "ad" in lv:
        current().notes.append("Amazon DSP creatives aren't read for setup checks yet; orders and line items are.")
    out = S.setup_result("account_id", acct, currency=currency, labels=DSP_LABELS,
                         campaigns=list(camps.values()) if "campaign" in lv else [],
                         adsets=groups if "adset" in lv else [], ads=[], truncated=False)
    out["unread_levels"] = ["ad"]           # no creatives were read: a line item's ad count is unknown, never 0
    return out


@c.tool(deadline_arg="deadline")
async def get_setup(ctx: Context, account_id: str, region: str, levels: list[str] | None = None,
                    campaign_ids: list[str] | None = None, adset_ids: list[str] | None = None,
                    ad_ids: list[str] | None = None, statuses: list[str] | None = None, max_ads: int = 5000,
                    ad_products: list[str] | None = None, deadline: float | None = None) -> dict[str, Any]:
    """Sponsored Products, Brands and Display campaigns, ad groups (level adset) and ads (product ads, SB ads) as
    they are set up: state and serving status, budgets and dates, bids, landing pages, headlines and moderation.
    ad_products: any of SPONSORED_PRODUCTS, SPONSORED_BRANDS, SPONSORED_DISPLAY (default all). For an Amazon DSP
    advertiser: its orders (campaign) and line items (adset). The shared setup shape (kit/setup.py), for quality checks."""
    acct = c.allow(account_id)
    pid, adv = _split(acct)
    base = _base(region)
    lv, want = S.levels_arg(levels), S.statuses_arg(statuses)
    if adv is not None:
        return await _dsp_setup(base, acct, adv, lv, want, _set_ids(campaign_ids, "campaign_ids"),
                                _set_ids(adset_ids, "adset_ids"))
    asked = [str(x).upper() for x in ad_products or PRODUCTS]
    if not asked or any(p not in PRODUCTS for p in asked):
        raise ToolError("ad_products: any of SPONSORED_PRODUCTS, SPONSORED_BRANDS, SPONSORED_DISPLAY.")
    asked = [p for p in asked if p in LISTS_FOR]                # Sponsored Television has no setup read here
    cids, gids = _set_ids(campaign_ids, "campaign_ids"), _set_ids(adset_ids, "adset_ids")
    aids = _set_ids(ad_ids, "ad_ids")
    states = [A_STATE[s] for s in sorted(want) if s in A_STATE]   # Amazon has no drafts in these APIs
    prof = await c.json("GET", f"{base}/v2/profiles/{pid}", headers=_headers(pid))
    currency, country = prof.get("currencyCode"), prof.get("countryCode")
    camps: dict[str, dict[str, Any]] = {}
    groups: dict[str, dict[str, Any]] = {}
    ads: list[dict[str, Any]] = []
    cap = max(1, min(int(max_ads or 5000), 50000))
    truncated = False
    for product in dict.fromkeys(asked) if states else []:
        kind = PRODUCTS[product]
        try:
            mine = {}
            for r in await _all(base, pid, kind, "campaign", states, {"campaignIdFilter": cids}):
                mine[str(r.get("campaignId"))] = _campaign(r, product)
            camps.update(mine)
            if mine and ("adset" in lv or "ad" in lv):
                flt = {"campaignIdFilter": cids, "adGroupIdFilter": gids}
                for r in await _all(base, pid, kind, "adset", states, flt):
                    cp = mine.get(str(r.get("campaignId")))
                    if cp is None:
                        continue
                    groups[str(r.get("adGroupId"))] = S.obj(
                        "adset", id=r.get("adGroupId"), name=r.get("name"), campaign_id=cp["id"],
                        status=S.shared_status(r.get("state"), A_STATUS), delivery=_serving(r) or None,
                        objective=cp.get("objective"), bid_strategy=cp.get("bid_strategy"),
                        optimization_goal=str(r.get("bidOptimization") or "").upper() or None,
                        bid_amount=r.get("defaultBid"), countries=[country] if country else None,
                        start=cp.get("start"), end=cp.get("end"),        # a Sponsored ad group runs on its campaign's dates (it has none of its own)
                        extra=_x(ad_product=product, tactic=r.get("tactic")))
            if mine and "ad" in lv and not truncated:
                flt = {"campaignIdFilter": cids, "adGroupIdFilter": gids, "adIdFilter": aids}
                async for page in _pages(base, pid, kind, "ad", states, flt):
                    for r in page:
                        g = groups.get(str(r.get("adGroupId")))
                        if g is None or g["campaign_id"] not in mine:
                            continue
                        if len(ads) >= cap:
                            truncated = True
                            break
                        ads.append(_ad(r, kind, product, g["campaign_id"]))
                    if truncated:
                        break
        except ApiError as e:
            if e.status == 401:
                raise
            current().notes.append(f"{product.replace('_', ' ').title()}: {e}")
    return S.setup_result("account_id", pid, currency=currency, labels=LABELS,
                          campaigns=list(camps.values()) if "campaign" in lv else [],
                          adsets=list(groups.values()) if "adset" in lv else [], ads=ads, truncated=truncated)


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
