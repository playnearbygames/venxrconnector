"""Shopify connector (MCP server). GraphQL Admin API, read only.

A store is connected with the merchant's own app (made in their Shopify Dev Dashboard and installed on the store):
the backend trades the app's client ID and secret for a 24-hour Admin API token and keeps it fresh. The store's
address and that token arrive together as X-Platform-Token: "<store>.myshopify.com|<token>". One connection is one
store.

Tools:
- list_accounts: the store (name, currency, time zone, plan)
- run_report: sales by day or in total, in venxr's shared column names, for the reports every platform shares
- sales_report: sales split by product, channel, country, discount and more (ShopifyQL underneath)
- run_shopifyql: any ShopifyQL query, for a question the two above don't cover (sales, sessions, customers…)
- list_products: the catalogue (status, vendor, type, stock, price range)
- list_orders: orders in a date range (totals, payment and delivery status, channel, discount codes). No customer
  names, emails, phones or addresses are read.

Needs the app scopes read_reports, read_orders, read_products (and read_all_orders for orders older than 60 days).
Days are the store's own time zone. Money is in the store's currency.
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import date
from typing import Any

from kit import ApiError, Connector, Context, ToolError, current

ADMIN = os.getenv("SHOPIFY_ADMIN_URL", "https://{shop}/admin").rstrip("/")     # tests: http://host/{shop}/admin
VERSION = os.getenv("SHOPIFY_API_VERSION", "2026-07")
_SHOP = re.compile(r"^[a-z0-9][a-z0-9-]{0,60}\.myshopify\.com$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_WORD = re.compile(r"^[a-z][a-z0-9_]{0,60}$")
# sales_report: what a row can be split by, and the numbers it carries (names from ShopifyQL's sales dataset)
GROUPS = ("product_title", "product_type", "product_vendor", "sales_channel", "billing_country", "billing_region",
          "shipping_country", "discount_code", "order_id", "customer_type", "referrer_source", "referrer_name")
MEASURES = ("orders", "gross_sales", "discounts", "returns", "net_sales", "shipping_charges", "taxes", "total_sales",
            "net_items_sold", "average_order_value")
PERIODS = ("day", "week", "month", "quarter", "year")
# the shared report columns from the sales dataset: an order is a conversion, total sales its value
SHARED = {"orders": "conversions", "total_sales": "conversion_value"}

c = Connector("shopify", "Shopify", account_key="account_id",
              normalize_account=lambda v: str(v).strip().lower(),
              instructions="Shopify: a store's sales reports (ShopifyQL), products and orders. Read only.")


def _creds() -> tuple[str, str]:
    shop, _, token = current().token.partition("|")
    shop = shop.strip().lower()
    if not _SHOP.match(shop) or not token:
        raise ToolError("Shopify is not connected. Ask the user to connect their store on the venxr dashboard.")
    return shop, token


def _store(account_id: Any = None) -> str:
    """The connected store; an id passed by the caller must be it (and switched on)."""
    shop, _ = _creds()
    if account_id not in (None, ""):
        want = c.allow(account_id)
        if want != shop:
            raise ToolError(f"{want} isn't the store this connection is for ({shop}).")
    return c.allow(shop)


async def _gql(query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
    """One GraphQL call. Shopify answers a throttled query with HTTP 200 and an error: wait the second it asks for."""
    shop, token = _creds()
    url = f"{ADMIN.format(shop=shop)}/api/{VERSION}/graphql.json"
    for attempt in range(4):
        r = await c.json("POST", url, json={"query": query, "variables": variables or {}},
                         headers={"X-Shopify-Access-Token": token, "Content-Type": "application/json"})
        errs = r.get("errors")
        if not errs:
            return r.get("data") or {}
        if isinstance(errs, str):
            raise ApiError(errs[:200])
        first = errs[0] if isinstance(errs, list) and errs else {}
        code = str(((first.get("extensions") or {}).get("code")) or "")
        if code == "THROTTLED" and attempt < 3 and current().left() > 5:
            await asyncio.sleep(1.0 + attempt)
            continue
        if code == "ACCESS_DENIED":
            raise ApiError("the app is missing a permission for this (" + str(first.get("message") or "")[:160] + "). "
                           "Add the scope in the app's settings in Shopify and reinstall it on the store", 403)
        raise ApiError(str(first.get("message") or "the query was refused")[:240])
    raise ApiError("Shopify kept throttling the request")


# ----------------------------------------------------------------------------- the store
@c.tool()
async def list_accounts(ctx: Context) -> dict[str, Any]:
    """The store this connection is for: id (its myshopify.com address), name, currency, time zone, plan."""
    shop, _ = _creds()
    d = await _gql("{ shop { name myshopifyDomain currencyCode ianaTimezone primaryDomain { host } "
                   "plan { publicDisplayName } } }")
    s = d.get("shop") or {}
    row = {"id": str(s.get("myshopifyDomain") or shop).lower(), "name": s.get("name") or shop,
           "currency": s.get("currencyCode"), "timezone": s.get("ianaTimezone"),
           "domain": (s.get("primaryDomain") or {}).get("host"), "plan": (s.get("plan") or {}).get("publicDisplayName")}
    out = c.only_allowed([row])
    return {"accounts": out, "count": len(out)}


# ----------------------------------------------------------------------------- ShopifyQL
def _number(v: Any, kind: str) -> Any:
    if v in (None, ""):
        return None
    k = kind.upper()
    try:
        if k in ("MONEY", "FLOAT", "PERCENT", "DECIMAL", "NUMBER"):
            return round(float(v), 4)
        if k in ("INTEGER", "INT"):
            return int(float(v))
    except (TypeError, ValueError):
        return v
    return v


async def _ql(query: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(columns, rows) of a ShopifyQL query; numbers come back as numbers."""
    d = await _gql("query($q: String!) { shopifyqlQuery(query: $q) { tableData { columns { name dataType displayName } "
                   "rows } parseErrors } }", {"q": query})
    res = d.get("shopifyqlQuery") or {}
    bad = res.get("parseErrors") or []
    if bad:
        first = bad[0]
        raise ToolError("Shopify couldn't read the query: "
                        + str(first.get("message") if isinstance(first, dict) else first)[:300])
    table = res.get("tableData") or {}
    cols = [{"name": str(x.get("name")), "type": str(x.get("dataType") or ""), "label": x.get("displayName")}
            for x in table.get("columns") or []]
    kinds = {x["name"]: x["type"] for x in cols}
    rows = []
    for raw in table.get("rows") or []:
        if isinstance(raw, list):                         # older API versions: a list of values in column order
            raw = {cols[i]["name"]: v for i, v in enumerate(raw) if i < len(cols)}
        rows.append({k: _number(v, kinds.get(k, "")) for k, v in raw.items()})
    return cols, rows


def _dates(start_date: str, end_date: str) -> tuple[str, str]:
    if not (_DATE.match(str(start_date)) and _DATE.match(str(end_date))):
        raise ToolError("start_date and end_date are YYYY-MM-DD.")
    if date.fromisoformat(end_date) < date.fromisoformat(start_date):
        raise ToolError("end_date is before start_date.")
    return start_date, end_date


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, accounts: list[dict], start_date: str, end_date: str, level: str = "account",
                     by_day: bool = False, wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
    """The store's sales over a date range (the store's time zone), optionally per day, in venxr's shared column
    names: conversions (orders) and conversion_value (total sales), plus gross_sales, discounts, returns,
    net_sales, shipping_charges, taxes and net_items_sold. A store has no campaigns: level is account."""
    if level != "account":
        raise ToolError("A Shopify store reports at account level (the store). For a split by product, channel or "
                        "country use sales_report.")
    accs = [a for a in accounts or [] if isinstance(a, dict) and a.get("id")]
    if len(accs) != 1:
        raise ToolError("A Shopify connection is one store: pass that one account.")
    shop = _store(accs[0]["id"])
    s, u = _dates(start_date, end_date)
    show = [m for m in MEASURES if m != "average_order_value"]
    _, got = await _ql(f"FROM sales SHOW {', '.join(show)} "
                       + ("TIMESERIES day " if by_day else "") + f"SINCE {s} UNTIL {u}")
    rows = []
    for r in got:
        row = {"account_id": shop, "account_name": accs[0].get("name"), "currency": accs[0].get("currency")}
        if by_day:
            row["date"] = str(r.get("day") or "")[:10]
        for m in show:
            row[SHARED.get(m, m)] = r.get(m) or 0
        rows.append(row)
    return c.rows_out(rows, status="done")


@c.tool(deadline_arg="deadline")
async def sales_report(ctx: Context, start_date: str, end_date: str, group_by: list[str] | None = None,
                       by: str | None = None, measures: list[str] | None = None, limit: int = 1000,
                       account_id: str | None = None, deadline: float | None = None) -> dict[str, Any]:
    """Sales split the way the question needs. group_by: any of product_title, product_type, product_vendor,
    sales_channel, billing_country, billing_region, shipping_country, discount_code, order_id, customer_type,
    referrer_source, referrer_name. by: day, week, month, quarter or year for a time series. measures (default all):
    orders, gross_sales, discounts, returns, net_sales, shipping_charges, taxes, total_sales, net_items_sold,
    average_order_value. Biggest total sales first."""
    shop = _store(account_id)
    s, u = _dates(start_date, end_date)
    groups = [str(g) for g in group_by or []]
    show = [str(m) for m in measures or MEASURES]
    if set(groups) - set(GROUPS) or set(show) - set(MEASURES) or (by and by not in PERIODS):
        raise ToolError(f"group_by: {', '.join(GROUPS)}. measures: {', '.join(MEASURES)}. by: {', '.join(PERIODS)}.")
    n = max(1, min(int(limit), c.max_rows))
    q = (f"FROM sales SHOW {', '.join(show)}" + (f" GROUP BY {', '.join(groups)}" if groups else "")
         + (f" TIMESERIES {by}" if by else "") + f" SINCE {s} UNTIL {u}"
         + (f" ORDER BY {'total_sales' if 'total_sales' in show else show[0]} DESC" if not by else "") + f" LIMIT {n}")
    cols, rows = await _ql(q)
    return c.rows_out([{"account_id": shop, **r} for r in rows], columns=cols, query=q)


@c.tool(deadline_arg="deadline")
async def run_shopifyql(ctx: Context, query: str, account_id: str | None = None,
                        deadline: float | None = None) -> dict[str, Any]:
    """Run a ShopifyQL query (Shopify's reporting language) for a question sales_report doesn't cover, e.g.
    "FROM sessions SHOW sessions, conversion_rate TIMESERIES day SINCE -30d" or "FROM sales SHOW total_sales GROUP BY
    product_title SINCE 2026-10-01 UNTIL 2026-10-31 ORDER BY total_sales DESC LIMIT 20". Starts with FROM; reads only."""
    shop = _store(account_id)
    q = " ".join(str(query or "").split())
    if not q.upper().startswith("FROM ") or len(q) > 4000 or ";" in q:
        raise ToolError("A ShopifyQL query starts with FROM <dataset> SHOW <columns> and has no semicolons.")
    cols, rows = await _ql(q)
    return c.rows_out([{"account_id": shop, **r} for r in rows], columns=cols)


# ----------------------------------------------------------------------------- products and orders
def _money(m: Any) -> float | None:
    try:
        return round(float(((m or {}).get("shopMoney") or m or {}).get("amount")), 2)
    except (TypeError, ValueError):
        return None


async def _pages(field: str, body: str, search: str | None, limit: int, sort: str) -> tuple[list[dict[str, Any]], bool]:
    """Follow a connection's pages up to `limit` nodes. (nodes, more left?)"""
    out: list[dict[str, Any]] = []
    cursor = None
    while len(out) < limit:
        d = await _gql("query($n: Int!, $after: String, $q: String) { %s(first: $n, after: $after, query: $q, %s) { "
                       "nodes { %s } pageInfo { hasNextPage endCursor } } }" % (field, sort, body),
                       {"n": min(100, limit - len(out)), "after": cursor, "q": search or None})
        conn = d.get(field) or {}
        out += [x for x in conn.get("nodes") or [] if isinstance(x, dict)]
        info = conn.get("pageInfo") or {}
        cursor = info.get("endCursor")
        if not info.get("hasNextPage") or not cursor:
            return out, False
    return out, True


@c.tool(deadline_arg="deadline")
async def list_products(ctx: Context, search: str | None = None, status: str | None = None, limit: int = 250,
                        account_id: str | None = None, deadline: float | None = None) -> dict[str, Any]:
    """The store's products: title, status (ACTIVE, DRAFT, ARCHIVED), vendor, type, stock in total, price range,
    variants and when it was last updated. search: words from the title, or Shopify's own search syntax
    (vendor:Acme, tag:sale). Newest change first."""
    shop = _store(account_id)
    if status and str(status).upper() not in ("ACTIVE", "DRAFT", "ARCHIVED"):
        raise ToolError("status: ACTIVE, DRAFT or ARCHIVED.")
    q = " ".join(x for x in (str(search or "").strip()[:200], f"status:{str(status).lower()}" if status else "") if x)
    nodes, more = await _pages("products", "id title handle status vendor productType totalInventory createdAt "
                               "updatedAt tags variantsCount { count } priceRangeV2 { minVariantPrice { amount "
                               "currencyCode } maxVariantPrice { amount } }", q, max(1, min(int(limit), 2000)),
                               "sortKey: UPDATED_AT, reverse: true")
    rows = [{"account_id": shop, "product_id": str(p.get("id") or "").rsplit("/", 1)[-1], "title": p.get("title"),
             "handle": p.get("handle"), "status": p.get("status"), "vendor": p.get("vendor"),
             "product_type": p.get("productType"), "stock": p.get("totalInventory"),
             "variants": (p.get("variantsCount") or {}).get("count"),
             "price_min": _money((p.get("priceRangeV2") or {}).get("minVariantPrice")),
             "price_max": _money((p.get("priceRangeV2") or {}).get("maxVariantPrice")),
             "currency": ((p.get("priceRangeV2") or {}).get("minVariantPrice") or {}).get("currencyCode"),
             "tags": p.get("tags") or [], "created": str(p.get("createdAt") or "")[:10],
             "updated": str(p.get("updatedAt") or "")[:10]} for p in nodes]
    return c.rows_out(rows, more=more)


@c.tool(deadline_arg="deadline")
async def list_orders(ctx: Context, start_date: str, end_date: str, payment_status: str | None = None,
                      limit: int = 250, account_id: str | None = None, deadline: float | None = None) -> dict[str, Any]:
    """Orders created in a date range (the store's time zone): order name, time, totals (subtotal, discounts,
    shipping, tax, total, refunded), payment and delivery status, channel, discount codes and item count. No
    customer details. payment_status: paid, pending, refunded, partially_refunded, authorized, voided. Newest
    first. Orders older than 60 days need the app's read_all_orders scope."""
    shop = _store(account_id)
    s, u = _dates(start_date, end_date)
    if payment_status and not _WORD.match(str(payment_status).lower()):
        raise ToolError("payment_status: paid, pending, refunded, partially_refunded, authorized or voided.")
    q = f"created_at:>={s} created_at:<={u}T23:59:59" + (f" financial_status:{str(payment_status).lower()}"
                                                          if payment_status else "")
    nodes, more = await _pages("orders", "id name createdAt cancelledAt displayFinancialStatus displayFulfillmentStatus "
                               "currencyCode sourceName discountCodes subtotalLineItemsQuantity "
                               "subtotalPriceSet { shopMoney { amount } } totalDiscountsSet { shopMoney { amount } } "
                               "totalShippingPriceSet { shopMoney { amount } } totalTaxSet { shopMoney { amount } } "
                               "totalPriceSet { shopMoney { amount } } totalRefundedSet { shopMoney { amount } }",
                               q, max(1, min(int(limit), 2000)), "sortKey: CREATED_AT, reverse: true")
    rows = [{"account_id": shop, "order_id": str(o.get("id") or "").rsplit("/", 1)[-1], "order": o.get("name"),
             "created_at": o.get("createdAt"), "cancelled": bool(o.get("cancelledAt")),
             "payment_status": o.get("displayFinancialStatus"), "delivery_status": o.get("displayFulfillmentStatus"),
             "channel": o.get("sourceName"), "discount_codes": o.get("discountCodes") or [],
             "items": o.get("subtotalLineItemsQuantity"), "currency": o.get("currencyCode"),
             "subtotal": _money(o.get("subtotalPriceSet")), "discounts": _money(o.get("totalDiscountsSet")),
             "shipping": _money(o.get("totalShippingPriceSet")), "tax": _money(o.get("totalTaxSet")),
             "total": _money(o.get("totalPriceSet")), "refunded": _money(o.get("totalRefundedSet"))} for o in nodes]
    return c.rows_out(rows, more=more)


if __name__ == "__main__":
    c.run()
