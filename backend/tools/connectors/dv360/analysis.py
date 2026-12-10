"""DV360 analysis: reports and settings put together, with the maths done here (never raw CSV for the model to add up).
Performance by preset, pacing against budget and flight, two periods compared, delivery problems, the best and worst
performers, conversions by Floodlight activity, video, viewability, deals, settings health and unusual days.

Reports are Bid Manager's (built in the background): a tool that isn't done in time answers {status: running,
report_ref}; calling it again with the same arguments and that report_ref collects it. Every money figure is in the
advertiser's currency and says which cost it is (spend = revenue in advertiser currency: what the advertiser pays).
Tools register on the server's own instance through register() (see catalog.py)."""
from __future__ import annotations

import asyncio
import math
import re
from datetime import date, timedelta
from types import ModuleType
from typing import Any

from kit import Context, ToolError, current

COST = "spend is Revenue (Advertiser Currency): what the advertiser pays DV360, in the advertiser's currency."
PRESETS = {
    "delivery": [],
    "video": ["METRIC_RICH_MEDIA_VIDEO_PLAYS", "METRIC_RICH_MEDIA_VIDEO_FIRST_QUARTILE_COMPLETES",
              "METRIC_RICH_MEDIA_VIDEO_MIDPOINTS", "METRIC_RICH_MEDIA_VIDEO_THIRD_QUARTILE_COMPLETES",
              "METRIC_RICH_MEDIA_VIDEO_COMPLETIONS", "METRIC_TRUEVIEW_VIEWS"],
    "viewability": ["METRIC_ACTIVE_VIEW_MEASURABLE_IMPRESSIONS", "METRIC_ACTIVE_VIEW_VIEWABLE_IMPRESSIONS"],
    "conversions": ["METRIC_LAST_CLICKS", "METRIC_LAST_IMPRESSIONS"],
    "youtube": ["METRIC_TRUEVIEW_VIEWS", "METRIC_RICH_MEDIA_VIDEO_COMPLETIONS"],
}
BREAKDOWNS = {"total": [], "day": ["FILTER_DATE"], "week": ["FILTER_WEEK"], "month": ["FILTER_MONTH"]}
LEVEL_ID = {"advertiser": "account_id", "campaign": "campaign_id", "insertion_order": "insertion_order_id",
            "line_item": "line_item_id"}
LEVEL_NAME = {"advertiser": "account_name", "campaign": "campaign_name", "insertion_order": "insertion_order_name",
              "line_item": "line_item_name"}
RANKABLE = {"cpa": "down", "cpc": "down", "cpm": "down", "cpv": "down", "ctr": "up", "vcr": "up", "viewable_rate": "up",
            "spend": "up", "impressions": "up", "clicks": "up", "conversions": "up"}
_REFS = re.compile(r"^(?:[a-z0-9_]{1,20}=\d{1,20}:\d{1,20};?){1,10}$")


def _f(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _ratio(n: float, d: float, scale: float = 1.0, nd: int = 4) -> float | None:
    return round(n / d * scale, nd) if d else None


def kpis(r: dict[str, Any]) -> dict[str, Any]:
    """The ratios of one row, from its summed parts: CTR (%), CPM, CPC, CPA, completion rate (%), CPV, viewable rate (%)."""
    spend, imps, clicks = _f(r.get("spend")), _f(r.get("impressions")), _f(r.get("clicks"))
    conv = _f(r.get("conversions"))
    plays, done, views = _f(r.get("video_starts")), _f(r.get("video_completions")), _f(r.get("views"))
    meas, viewable = _f(r.get("measurable_impressions")), _f(r.get("viewable_impressions"))
    out = {"ctr": _ratio(clicks, imps, 100), "cpm": _ratio(spend, imps, 1000, 2), "cpc": _ratio(spend, clicks, 1, 2),
           "cpa": _ratio(spend, conv, 1, 2)}
    if "video_starts" in r or "video_completions" in r or "views" in r:
        out.update(vcr=_ratio(done, plays or imps, 100), cpv=_ratio(spend, views or done, 1, 4))
    if "measurable_impressions" in r or "viewable_impressions" in r:
        out["viewable_rate"] = _ratio(viewable, meas, 100)
    return out


def register(c: Any, M: ModuleType) -> None:
    """Add this module's tools to `c`; `M` is the running server module (its helpers and constants)."""

    def ids_of(**lists: list[str] | None) -> dict[str, list[str] | None]:
        return {k: v for k, v in lists.items()}

    async def collect(refs: dict[str, tuple[str, str]], need: dict[str, tuple[str, ...]], aid: str,
                      wait_s: float) -> tuple[dict[str, list[dict[str, Any]]] | None, str]:
        """Wait (up to wait_s) for several reports: (rows by name, or None when not all are in; the ref to collect them)."""
        got: dict[str, list[dict[str, Any]]] = {}
        stop = asyncio.get_running_loop().time() + min(current().left() - 10, max(0.0, float(wait_s)))
        while True:
            for k, (q, r) in refs.items():
                if k not in got:
                    _state, rows = await M._check(q, r, {aid}, need.get(k, ("account_id", "spend")))
                    if rows is not None:
                        got[k] = rows
            if len(got) == len(refs) or asyncio.get_running_loop().time() + M.POLL_S > stop:
                break
            await asyncio.sleep(M.POLL_S)
        ref = ";".join(f"{k}={q}:{r}" for k, (q, r) in refs.items())
        return (got if len(got) == len(refs) else None), ref

    def parse_refs(ref: str, names: set[str]) -> dict[str, tuple[str, str]]:
        if not _REFS.match(str(ref or "")):
            raise ToolError("report_ref isn't one this connector gave out.")
        out: dict[str, tuple[str, str]] = {}
        for x in str(ref).strip(";").split(";"):
            k, v = x.split("=", 1)
            q, _, r = v.partition(":")
            out[k] = (q, r)
        if set(out) != names:
            raise ToolError("report_ref belongs to another tool or other arguments: ask again without it.")
        return out

    def running(ref: str, n: int, of: int) -> dict[str, Any]:
        return {"status": "running", "report_ref": ref, "ready": n, "of": of,
                "note": "DV360 is still building these reports. Call again with the same arguments and this report_ref."}

    def yesterday() -> str:
        return (date.today() - timedelta(days=1)).isoformat()

    def level_ok(level: str) -> str:
        if level not in LEVEL_ID:
            raise ToolError(f"level is one of {', '.join(LEVEL_ID)}.")
        return level

    def with_kpis(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{**r, **kpis(r)} for r in rows]

    def summed(rows: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
        """Rows added up per key (an id column): numbers summed, the rest kept from the first row."""
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            k = str(r.get(key) or "")
            if k not in out:
                out[k] = dict(r)
                continue
            for f, v in r.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool) and not f.endswith("_id"):
                    out[k][f] = (out[k].get(f) or 0) + v
        return out

    # ------------------------------------------------------------------ performance, video, viewability
    async def performance(aid: str, start_date: str | None, end_date: str | None, level: str, preset: str, breakdown: str,
                          only: dict[str, list[str] | None], report_ref: str | None, wait_s: float,
                          dims: list[str] | None = None) -> dict[str, Any]:
        level_ok(level)
        if preset not in PRESETS:
            raise ToolError(f"preset is one of {', '.join(PRESETS)} (reach: get_reach).")
        if breakdown not in BREAKDOWNS:
            raise ToolError(f"breakdown is one of {', '.join(BREAKDOWNS)}.")
        if report_ref:
            refs = parse_refs(report_ref, {"perf"})
        else:
            if not (start_date and end_date):
                raise ToolError("Pass start_date and end_date (YYYY-MM-DD).")
            refs = {"perf": await M._create([aid], start_date, end_date, level, False, PRESETS[preset],
                                            BREAKDOWNS[breakdown] + (dims or []), only)}
        got, ref = await collect(refs, {}, aid, wait_s)
        if got is None:
            return running(ref, 0, 1)
        rows = with_kpis(got["perf"])
        total = {k: round(sum(_f(r.get(k)) for r in rows), 2) for k in
                 ("spend", "impressions", "clicks", "conversions", "video_starts", "video_completions", "views",
                  "measurable_impressions", "viewable_impressions") if any(k in r for r in rows)}
        cur = next((r.get("currency") for r in rows if r.get("currency")), None)
        return {"status": "done", "account_id": aid, "level": level, "preset": preset, "breakdown": breakdown,
                "currency": cur, "cost": COST, "totals": {**total, **kpis(total)}, **c.rows_out(rows)}

    @c.tool(deadline_arg="deadline")
    async def get_performance(ctx: Context, account_id: str, start_date: str | None = None, end_date: str | None = None,
                              level: str = "campaign", preset: str = "delivery", breakdown: str = "total",
                              campaign_ids: list[str] | None = None, insertion_order_ids: list[str] | None = None,
                              line_item_ids: list[str] | None = None, report_ref: str | None = None, wait_s: float = 40,
                              deadline: float | None = None) -> dict[str, Any]:
        """Performance with the maths done: per advertiser, campaign, insertion_order or line_item (level), as one
        total or by day, week or month (breakdown). preset adds what to look at: delivery (spend, impressions,
        clicks, conversions), video (starts, quartiles, completions, views), viewability (measurable and viewable
        impressions), conversions (post-click, post-view) or youtube (views, completions). Every row and the totals
        carry CTR %, CPM, CPC, CPA and, where the preset has them, completion rate %, CPV and viewable rate %."""
        aid = c.allow(account_id)
        return await performance(aid, start_date, end_date, level, preset, breakdown,
                                 ids_of(campaign_ids=campaign_ids, insertion_order_ids=insertion_order_ids,
                                        line_item_ids=line_item_ids), report_ref, wait_s)

    @c.tool(deadline_arg="deadline")
    async def video_report(ctx: Context, account_id: str, start_date: str | None = None, end_date: str | None = None,
                           level: str = "line_item", breakdown: str = "total", report_ref: str | None = None,
                           wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
        """Video: starts, first quartile, midpoint, third quartile and complete views, YouTube views, completion rate %
        and CPV, per level and breakdown (as get_performance with preset video)."""
        aid = c.allow(account_id)
        out = await performance(aid, start_date, end_date, level, "video", breakdown, {}, report_ref, wait_s)
        for r in out.get("rows") or []:
            starts = _f(r.get("video_starts"))
            for k in ("video_q1", "video_midpoints", "video_q3", "video_completions"):
                if starts and k in r:
                    r[f"{k}_pct"] = _ratio(_f(r[k]), starts, 100, 2)
        return out

    @c.tool(deadline_arg="deadline")
    async def viewability_report(ctx: Context, account_id: str, start_date: str | None = None, end_date: str | None = None,
                                 level: str = "line_item", by: str = "none", report_ref: str | None = None,
                                 wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
        """Viewability: measurable and viewable impressions and viewable rate %, with spend and CPM, per level, and by
        site or exchange when asked (by: none, site, exchange)."""
        aid = c.allow(account_id)
        dims = {"none": [], "site": ["FILTER_APP_URL"], "exchange": ["FILTER_EXCHANGE_ID", "FILTER_EXCHANGE"]}.get(by)
        if dims is None:
            raise ToolError("by is none, site or exchange.")
        out = await performance(aid, start_date, end_date, level, "viewability", "total", {}, report_ref, wait_s, dims)
        for r in out.get("rows") or []:
            r["viewable_cpm"] = _ratio(_f(r.get("spend")), _f(r.get("viewable_impressions")), 1000, 2)
        return out

    # ------------------------------------------------------------------ pacing
    async def active(aid: str, path: str) -> list[dict[str, Any]]:
        return await M._list(f"advertisers/{aid}/{path}", path, {"pageSize": 200, "filter": 'entityStatus="ENTITY_STATUS_ACTIVE"'})

    def pace(budget: float, spent: float, start: str, end: str, today: date) -> dict[str, Any]:
        """Spend against a budget over its dates: how far through, what should be spent by now, on/under/over pace and
        the spend at the end if it carries on as it is."""
        s, e = date.fromisoformat(start), date.fromisoformat(end)
        total = (e - s).days + 1
        done = max(0, min((min(today, e + timedelta(days=1)) - s).days, total))     # whole days passed (today isn't over)
        expected = budget * done / total if total else 0
        p = _ratio(spent, expected, 100, 1)
        projected = round(spent / done * total, 2) if done else None
        left = max(0, total - done)
        return {"budget": round(budget, 2), "spent": round(spent, 2), "start_date": start, "end_date": end,
                "days_total": total, "days_passed": done, "expected_by_now": round(expected, 2), "pace_pct": p,
                "pace": None if p is None else "over" if p > 110 else "under" if p < 90 else "on track",
                "projected_end_spend": projected,
                "daily_needed": round(max(0.0, budget - spent) / left, 2) if left else None}

    async def pacing_rows(aid: str, ios: list[dict[str, Any]], rows: list[dict[str, Any]], today: date) -> list[dict[str, Any]]:
        by_io: dict[str, float] = {}
        out = []
        for io_ in ios:
            o = M._obj("adset", aid, io_)
            seg = M._current(o["budget_segments"], today)
            if not seg or o["budget_unit"] != "CURRENCY" or not seg["amount"]:
                out.append({"insertion_order_id": o["id"], "name": o["name"], "pace": None,
                            "why": "no money budget segment runs today"})
                continue
            spent = sum(_f(r.get("spend")) for r in rows if str(r.get("insertion_order_id")) == o["id"]
                        and seg["start_date"] <= str(r.get("date") or "")[:10] <= (seg["end_date"] or "9999"))
            by_io[o["id"]] = spent
            out.append({"insertion_order_id": o["id"], "name": o["name"], "campaign_id": o["campaign_id"],
                        **pace(int(seg["amount"]) / 1e6, spent, seg["start_date"], seg["end_date"] or yesterday(), today)})
        return out

    @c.tool(deadline_arg="deadline")
    async def get_pacing(ctx: Context, account_id: str, insertion_order_ids: list[str] | None = None,
                         report_ref: str | None = None, wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
        """Pacing of the active insertion orders (or just these ids): the budget segment running today, spend so far in
        it, what should be spent by now (budget x days passed / days in the segment), pace % and on track / under /
        over (within 10%), the spend at the end at this rate, and the daily spend needed to land on budget."""
        aid = c.allow(account_id)
        want = set(M._nums(insertion_order_ids, "insertion order"))
        ios = [x for x in await active(aid, "insertionOrders") if not want or str(x.get("insertionOrderId")) in want]
        today = date.today()
        starts = [s["start_date"] for x in ios if (s := M._current(M._segments(x), today)) and s["start_date"]]
        if not starts:
            return {"status": "done", "account_id": aid, "insertion_orders": await pacing_rows(aid, ios, [], today), "cost": COST}
        if report_ref:
            refs = parse_refs(report_ref, {"spend"})
        else:
            first = min(starts)
            refs = {"spend": await M._create([aid], first, max(first, yesterday()), "insertion_order", True, None, [],
                                             {"insertion_order_ids": sorted(want) or None})}
        got, ref = await collect(refs, {}, aid, wait_s)
        if got is None:
            return running(ref, 0, 1)
        for r in got["spend"]:
            r["date"] = str(r.get("date") or "").replace("/", "-")
        rows = await pacing_rows(aid, ios, got["spend"], today)
        return {"status": "done", "account_id": aid, "cost": COST, "insertion_orders": rows,
                "currency": next((r.get("currency") for r in got["spend"] if r.get("currency")), None)}

    # ------------------------------------------------------------------ comparing periods, ranking
    @c.tool(deadline_arg="deadline")
    async def compare_periods(ctx: Context, account_id: str, start_date: str, end_date: str,
                              compare_start_date: str | None = None, compare_end_date: str | None = None,
                              level: str = "campaign", report_ref: str | None = None, wait_s: float = 40,
                              deadline: float | None = None) -> dict[str, Any]:
        """Two periods side by side (week on week, month on month or any dates): per level row and in total, spend,
        impressions, clicks, conversions, CTR, CPM, CPC and CPA in each, with the change and % change. The comparison
        period defaults to the one just before, of the same length."""
        aid = c.allow(account_id)
        level_ok(level)
        if not (compare_start_date and compare_end_date):
            s, e = date.fromisoformat(start_date), date.fromisoformat(end_date)
            n = (e - s).days + 1
            compare_start_date, compare_end_date = (s - timedelta(days=n)).isoformat(), (s - timedelta(days=1)).isoformat()
        if report_ref:
            refs = parse_refs(report_ref, {"cur", "prev"})
        else:
            refs = {"cur": await M._create([aid], start_date, end_date, level, False, None, [], {}),
                    "prev": await M._create([aid], compare_start_date, compare_end_date, level, False, None, [], {})}
        got, ref = await collect(refs, {}, aid, wait_s)
        if got is None:
            return running(ref, 0, 2)
        key = LEVEL_ID[level]
        cur, prev = summed(got["cur"], key), summed(got["prev"], key)
        nums = ("spend", "impressions", "clicks", "conversions")

        def side(r: dict[str, Any] | None) -> dict[str, Any]:
            base = {k: round(_f((r or {}).get(k)), 2) for k in nums}
            return {**base, **kpis(base)}

        def delta(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
            out = {}
            for k in (*nums, "ctr", "cpm", "cpc", "cpa"):
                x, y = a.get(k), b.get(k)
                if x is None or y is None:
                    continue
                out[f"{k}_change"] = round(x - y, 4)
                out[f"{k}_change_pct"] = _ratio(x - y, y, 100, 1)
            return out
        rows = []
        for k in sorted(set(cur) | set(prev)):
            a, b = side(cur.get(k)), side(prev.get(k))
            name = (cur.get(k) or prev.get(k) or {}).get(LEVEL_NAME[level])
            rows.append({key: k, "name": name, **{f"{f}": v for f, v in a.items()},
                         **{f"previous_{f}": v for f, v in b.items()}, **delta(a, b)})
        ta = side({f: sum(_f(r.get(f)) for r in got["cur"]) for f in nums})
        tb = side({f: sum(_f(r.get(f)) for r in got["prev"]) for f in nums})
        return {"status": "done", "account_id": aid, "level": level, "period": [start_date, end_date],
                "previous_period": [compare_start_date, compare_end_date], "cost": COST,
                "totals": {**ta, **{f"previous_{f}": v for f, v in tb.items()}, **delta(ta, tb)}, **c.rows_out(rows)}

    @c.tool(deadline_arg="deadline")
    async def rank_performers(ctx: Context, account_id: str, start_date: str, end_date: str, metric: str = "cpa",
                              level: str = "line_item", top: int = 10, min_impressions: int = 1000,
                              report_ref: str | None = None, wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
        """The best and worst performers by one metric (cpa, cpc, cpm, cpv, ctr, vcr, viewable_rate, spend, impressions,
        clicks, conversions), among those with at least min_impressions (so a handful of impressions never tops the
        list): top best and top worst, each with its numbers."""
        aid = c.allow(account_id)
        level_ok(level)
        if metric not in RANKABLE:
            raise ToolError(f"metric is one of {', '.join(RANKABLE)}.")
        preset = "video" if metric in ("vcr", "cpv") else "viewability" if metric == "viewable_rate" else "delivery"
        out = await performance(aid, start_date, end_date, level, preset, "total", {}, report_ref, wait_s)
        if out.get("status") != "done":
            return out
        key = LEVEL_ID[level]
        rows = [{**r, **kpis(r)} for r in summed(out["rows"], key).values() if _f(r.get("impressions")) >= max(0, int(min_impressions))]
        rows = [r for r in rows if r.get(metric) is not None]
        rows.sort(key=lambda r: r[metric], reverse=RANKABLE[metric] == "up")
        n = max(1, min(int(top), 50))
        pick = lambda r: {key: r.get(key), "name": r.get(LEVEL_NAME[level]), metric: r[metric],
                          **{k: r.get(k) for k in ("spend", "impressions", "clicks", "conversions")}}
        return {"status": "done", "account_id": aid, "metric": metric, "better": RANKABLE[metric], "ranked": len(rows),
                "best": [pick(r) for r in rows[:n]], "worst": [pick(r) for r in rows[::-1][:n]], "cost": COST,
                "currency": out.get("currency")}

    # ------------------------------------------------------------------ conversions, deals
    CONV = ["METRIC_TOTAL_CONVERSIONS", "METRIC_LAST_CLICKS", "METRIC_LAST_IMPRESSIONS", "METRIC_CM360_POST_CLICK_REVENUE",
            "METRIC_CM360_POST_VIEW_REVENUE"]

    @c.tool(deadline_arg="deadline")
    async def conversion_report(ctx: Context, account_id: str, start_date: str, end_date: str, level: str = "advertiser",
                                report_ref: str | None = None, wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
        """Conversions by Floodlight activity: total, post-click and post-view conversions and Campaign Manager 360
        post-click / post-view revenue, per level; with spend from a second report, CPA per level row and in total.
        (Floodlight dimensions only go with conversion metrics, so spend is read on its own.)"""
        aid = c.allow(account_id)
        level_ok(level)
        if report_ref:
            refs = parse_refs(report_ref, {"conv", "spend"})
        else:
            refs = {"conv": await M._create([aid], start_date, end_date, level, False, None,
                                            ["FILTER_FLOODLIGHT_ACTIVITY_ID", "FILTER_FLOODLIGHT_ACTIVITY"], {}, base=CONV),
                    "spend": await M._create([aid], start_date, end_date, level, False, None, [], {})}
        got, ref = await collect(refs, {"conv": ("account_id",)}, aid, wait_s)
        if got is None:
            return running(ref, 0, 2)
        key = LEVEL_ID[level]
        spend = {k: _f(r.get("spend")) for k, r in summed(got["spend"], key).items()}
        conv = summed(got["conv"], key)
        per_level = [{key: k, "name": r.get(LEVEL_NAME[level]), "spend": round(spend.get(k, 0), 2),
                      "conversions": _f(r.get("conversions")), "cpa": _ratio(spend.get(k, 0), _f(r.get("conversions")), 1, 2)}
                     for k, r in conv.items()]
        tot_conv, tot_spend = sum(_f(r.get("conversions")) for r in got["conv"]), sum(spend.values())
        return {"status": "done", "account_id": aid, "level": level, "cost": COST,
                "totals": {"spend": round(tot_spend, 2), "conversions": tot_conv, "cpa": _ratio(tot_spend, tot_conv, 1, 2),
                           "post_click_conversions": sum(_f(r.get("post_click_conversions")) for r in got["conv"]),
                           "post_view_conversions": sum(_f(r.get("post_view_conversions")) for r in got["conv"])},
                "by_level": per_level, **c.rows_out(got["conv"])}

    @c.tool(deadline_arg="deadline")
    async def deal_performance(ctx: Context, account_id: str, start_date: str, end_date: str, report_ref: str | None = None,
                               wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
        """Delivery and cost per deal (inventory source): spend, impressions, clicks, CPM and CTR, with each deal's
        settings (type, commitment, rate, units bought); for a guaranteed deal, impressions delivered against those
        bought (%)."""
        aid = c.allow(account_id)
        if report_ref:
            refs = parse_refs(report_ref, {"deals"})
        else:
            refs = {"deals": await M._create([aid], start_date, end_date, "advertiser", False, None,
                                             ["FILTER_INVENTORY_SOURCE", "FILTER_INVENTORY_SOURCE_NAME"], {})}
        got, ref = await collect(refs, {}, aid, wait_s)
        if got is None:
            return running(ref, 0, 1)
        srcs = {str(s.get("inventorySourceId")): s for s in await M._list(
            "inventorySources", "inventorySources", {"advertiserId": aid, "pageSize": 200})}
        rows = []
        for r in got["deals"]:
            sid = str(r.get("inventory_source_id") or r.get("inventory_source") or "")
            s = srcs.get(sid) or {}
            units = str((s.get("rateDetails") or {}).get("unitsPurchased") or "")
            guaranteed = s.get("commitment") == "INVENTORY_SOURCE_COMMITMENT_GUARANTEED"
            rows.append({**r, **kpis(r), "deal_id": s.get("dealId"),
                         "commitment": str(s.get("commitment") or "").removeprefix("INVENTORY_SOURCE_COMMITMENT_") or None,
                         "rate_type": str((s.get("rateDetails") or {}).get("inventorySourceRateType") or "")
                         .removeprefix("INVENTORY_SOURCE_RATE_TYPE_") or None,
                         "units_purchased": int(units) if units.isdigit() else None,
                         "delivered_pct": _ratio(_f(r.get("impressions")), int(units), 100, 1) if guaranteed and units.isdigit()
                         and int(units) else None})
        return {"status": "done", "account_id": aid, "cost": COST, **c.rows_out(rows)}

    # ------------------------------------------------------------------ settings health, delivery problems, anomalies
    @c.tool(deadline_arg="deadline")
    async def config_health_check(ctx: Context, account_id: str, deadline: float | None = None) -> dict[str, Any]:
        """Settings problems on what is live (no report needed): active line items with no creatives (YouTube ones
        keep their ads elsewhere and are left out), active campaigns, insertion orders and line items with no
        frequency cap, active line items whose own flight has ended, active insertion orders with no budget segment
        running now or later, and active line items' creatives that failed review."""
        aid = c.allow(account_id)
        today = date.today().isoformat()
        camps, ios, lis = await asyncio.gather(active(aid, "campaigns"), active(aid, "insertionOrders"), active(aid, "lineItems"))
        issues: list[dict[str, Any]] = []

        def add(kind: str, level: str, o: dict[str, Any], why: str) -> None:
            issues.append({"issue": kind, "level": level, "id": o["id"], "name": o["name"], "why": why})
        for raw, level in [*((x, "campaign") for x in camps), *((x, "adset") for x in ios), *((x, "ad") for x in lis)]:
            o = M._obj(level, aid, raw)
            word = {"campaign": "campaign", "adset": "insertion_order", "ad": "line_item"}[level]
            if (o.get("frequency_cap") or {}).get("unlimited"):
                add("no_frequency_cap", word, o, "no frequency cap (unlimited)")
            if level == "adset":
                segs = o["budget_segments"]
                if not any((s["end_date"] or "9999") >= today for s in segs):
                    add("no_budget_ahead", word, o, "no budget segment runs today or later: it can't spend")
            if level == "ad":
                if o["flight_type"] == "CUSTOM" and o["end_date"] and o["end_date"] < today:
                    add("flight_ended", word, o, f"its flight ended on {o['end_date']} but it is still active")
                if not o["creative_ids"] and not o["line_item_type"].startswith("YOUTUBE"):
                    add("no_creatives", word, o, "no creatives assigned: it can't serve")
        cr_ids = sorted({x for raw in lis for x in map(str, raw.get("creativeIds") or [])})
        if cr_ids:
            for cr in await M._list_by(f"advertisers/{aid}/creatives", "creatives", "creativeId", cr_ids):
                st = str((cr.get("reviewStatus") or {}).get("approvalStatus") or "")
                if st.endswith("REJECTED_NOT_SERVABLE"):
                    issues.append({"issue": "creative_rejected", "level": "creative", "id": str(cr.get("creativeId")),
                                   "name": cr.get("displayName"), "why": "failed review: it doesn't serve"})
        counts: dict[str, int] = {}
        for i in issues:
            counts[i["issue"]] = counts.get(i["issue"], 0) + 1
        return {"account_id": aid, "checked": {"campaigns": len(camps), "insertion_orders": len(ios), "line_items": len(lis)},
                "counts": counts, "issues": issues[:500], "truncated": len(issues) > 500}

    @c.tool(deadline_arg="deadline")
    async def find_delivery_issues(ctx: Context, account_id: str, days: int = 7, report_ref: str | None = None,
                                   wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
        """Delivery problems on what is live: active line items with no delivery in the last `days` days (or very low:
        under 20% of their daily maximum), insertion orders pacing under 80% of where they should be, flights ending
        within 7 days, and insertion orders whose budget runs out within 7 days with no segment after it."""
        aid = c.allow(account_id)
        n = max(1, min(int(days), 30))
        today = date.today()
        ios, lis = await asyncio.gather(active(aid, "insertionOrders"), active(aid, "lineItems"))
        starts = [s["start_date"] for x in ios if (s := M._current(M._segments(x), today)) and s["start_date"]]
        since = (today - timedelta(days=n)).isoformat()
        if report_ref:
            refs = parse_refs(report_ref, {"li", "io"})
        else:
            refs = {"li": await M._create([aid], since, yesterday(), "line_item", False, None, [], {}),
                    "io": await M._create([aid], min(starts + [since]), yesterday(), "insertion_order", True, None, [], {})}
        got, ref = await collect(refs, {}, aid, wait_s)
        if got is None:
            return running(ref, 0, 2)
        for r in got["io"]:
            r["date"] = str(r.get("date") or "").replace("/", "-")
        delivered = summed(got["li"], "line_item_id")
        issues: list[dict[str, Any]] = []
        soon = (today + timedelta(days=7)).isoformat()
        for raw in lis:
            o = M._obj("ad", aid, raw)
            if o["flight_type"] == "CUSTOM" and o["start_date"] and o["start_date"] > yesterday():
                continue                                            # not started yet: nothing to deliver
            got_li = delivered.get(o["id"]) or {}
            imps, spend = _f(got_li.get("impressions")), _f(got_li.get("spend"))
            if not imps:
                issues.append({"issue": "no_delivery", "level": "line_item", "id": o["id"], "name": o["name"],
                               "why": f"no impressions in the last {n} days", "warnings": o["warnings"]})
            elif o["pacing_period"] == "DAILY" and o["daily_max"] and spend < 0.2 * int(o["daily_max"]) / 1e6 * n:
                issues.append({"issue": "low_delivery", "level": "line_item", "id": o["id"], "name": o["name"],
                               "why": f"spent {spend:.2f} in {n} days, under 20% of its daily maximum"})
            if o["flight_type"] == "CUSTOM" and o["end_date"] and today.isoformat() <= o["end_date"] <= soon:
                issues.append({"issue": "flight_ending", "level": "line_item", "id": o["id"], "name": o["name"],
                               "why": f"its flight ends on {o['end_date']}"})
        for p in await pacing_rows(aid, ios, got["io"], today):
            if p.get("pace") == "under" and (p.get("pace_pct") or 100) < 80:
                issues.append({"issue": "under_pacing", "level": "insertion_order", "id": p["insertion_order_id"],
                               "name": p["name"], "why": f"at {p['pace_pct']}% of where it should be"})
        for raw in ios:
            o = M._obj("adset", aid, raw)
            seg = M._current(o["budget_segments"], today)
            later = [s for s in o["budget_segments"] if (s["start_date"] or "") > today.isoformat()]
            if seg and seg["end_date"] and seg["end_date"] <= soon and not later:
                issues.append({"issue": "budget_ending", "level": "insertion_order", "id": o["id"], "name": o["name"],
                               "why": f"its budget segment ends on {seg['end_date']} with none after it"})
        counts: dict[str, int] = {}
        for i in issues:
            counts[i["issue"]] = counts.get(i["issue"], 0) + 1
        return {"status": "done", "account_id": aid, "days": n, "counts": counts, "issues": issues[:500],
                "checked": {"line_items": len(lis), "insertion_orders": len(ios)}}

    @c.tool(deadline_arg="deadline")
    async def detect_anomalies(ctx: Context, account_id: str, days: int = 30, metrics: list[str] | None = None,
                               threshold: float = 3.0, window: int = 14, level: str = "advertiser",
                               report_ref: str | None = None, wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
        """Days that moved far from the usual: for each of the last `days` days, spend, CPM, CTR or CPA (metrics)
        against the mean of the `window` days before it; a day more than `threshold` standard deviations away is
        listed with its value, the usual value and the direction. Per advertiser or campaign (level)."""
        aid = c.allow(account_id)
        if level not in ("advertiser", "campaign"):
            raise ToolError("level is advertiser or campaign.")
        mets = [m for m in metrics or ["spend", "cpm", "ctr", "cpa"]]
        if any(m not in ("spend", "impressions", "clicks", "conversions", "cpm", "ctr", "cpc", "cpa") for m in mets):
            raise ToolError("metrics are among spend, impressions, clicks, conversions, cpm, ctr, cpc, cpa.")
        n, w = max(1, min(int(days), 90)), max(3, min(int(window), 30))
        start = (date.today() - timedelta(days=n + w)).isoformat()
        out = await performance(aid, start, yesterday(), level, "delivery", "day", {}, report_ref, wait_s)
        if out.get("status") != "done":
            return out
        key = LEVEL_ID[level]
        series: dict[str, list[dict[str, Any]]] = {}
        for r in out["rows"]:
            series.setdefault(str(r.get(key)), []).append(r)
        found = []
        for k, rows in series.items():
            rows.sort(key=lambda r: str(r.get("date")))
            for i in range(w, len(rows)):
                for m in mets:
                    past = [x.get(m) for x in rows[i - w:i] if x.get(m) is not None]
                    v = rows[i].get(m)
                    if v is None or len(past) < 3:
                        continue
                    mean = sum(past) / len(past)
                    sd = math.sqrt(sum((x - mean) ** 2 for x in past) / (len(past) - 1))
                    if sd and abs(v - mean) > threshold * sd:
                        found.append({key: k, "name": rows[i].get(LEVEL_NAME[level]), "date": str(rows[i].get("date"))[:10].replace("/", "-"),
                                      "metric": m, "value": v, "usual": round(mean, 4), "sd": round(sd, 4),
                                      "deviations": round((v - mean) / sd, 1), "direction": "up" if v > mean else "down"})
        return {"status": "done", "account_id": aid, "days": n, "window": w, "threshold": threshold, "cost": COST,
                "anomalies": sorted(found, key=lambda x: -abs(x["deviations"]))[:200]}
