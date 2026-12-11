import { ProviderError, mapLimit, readJson } from './common.js';

/**
 * Display & Video 360 (API v4) and Bid Manager (API v2, reporting).
 * Same Google OAuth client as Google Ads; the user signs in with the display-video + doubleclickbidmanager scopes.
 */

export const DV360_SCOPES = [
  'openid',
  'email',
  'https://www.googleapis.com/auth/display-video',
  'https://www.googleapis.com/auth/doubleclickbidmanager',
];

const DV = 'https://displayvideo.googleapis.com/v4';
const BM = 'https://doubleclickbidmanager.googleapis.com/v2';

function apiError(api: string, status: number, body: any): ProviderError {
  const e = body?.error ?? {};
  let msg: string = e.message ?? body?.raw ?? `HTTP ${status}`;
  if (status === 403 && /has not been used|is disabled|SERVICE_DISABLED/i.test(msg))
    msg = `The ${api} is not enabled in the Google Cloud project. Enable it in Google Cloud Console → APIs & Services → Library. (${msg})`;
  return new ProviderError(`${api} error${e.status ? ` (${e.status})` : ''}: ${msg}`, status === 401);
}

async function call(api: 'DV360 API' | 'Bid Manager API', token: string, url: string, init: RequestInit = {}, timeoutMs = 60_000) {
  const res = await fetch(url, {
    ...init,
    headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json', ...(init.headers ?? {}) },
    signal: AbortSignal.timeout(timeoutMs),
  });
  const body = await readJson(res);
  if (!res.ok) throw apiError(api, res.status, body);
  return body;
}

const dv = (token: string, path: string, init?: RequestInit) => call('DV360 API', token, `${DV}${path}`, init);
const bm = (token: string, path: string, init?: RequestInit) => call('Bid Manager API', token, `${BM}${path}`, init);

/** Follows nextPageToken until `max` items are collected. */
async function listAll(token: string, path: string, key: string, params: Record<string, string | undefined> = {}, max = 20_000) {
  const items: any[] = [];
  let pageToken: string | undefined;
  do {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries({ ...params, pageSize: '200', pageToken })) if (v) q.set(k, v);
    const body = await dv(token, `${path}?${q}`);
    items.push(...(body[key] ?? []));
    pageToken = body.nextPageToken;
  } while (pageToken && items.length < max);
  return { items: items.slice(0, max), truncated: Boolean(pageToken) || items.length > max };
}

const id = (v: unknown) => String(v ?? '').replace(/\D/g, '');
const micros = (v: unknown) => (v === undefined || v === null || v === '' ? null : Number(v) / 1e6);
const date = (d: any) => (d?.year ? `${d.year}-${String(d.month).padStart(2, '0')}-${String(d.day).padStart(2, '0')}` : null);
const status = (s: unknown) => (typeof s === 'string' ? s.replace(/^ENTITY_STATUS_/, '') : s);

export type StatusFilter = 'active' | 'paused' | 'running_or_paused' | 'all';
function statusFilter(s: StatusFilter | undefined): string | undefined {
  switch (s ?? 'running_or_paused') {
    case 'active':
      return 'entityStatus="ENTITY_STATUS_ACTIVE"';
    case 'paused':
      return 'entityStatus="ENTITY_STATUS_PAUSED"';
    case 'running_or_paused':
      return '(entityStatus="ENTITY_STATUS_ACTIVE" OR entityStatus="ENTITY_STATUS_PAUSED" OR entityStatus="ENTITY_STATUS_DRAFT")';
    default:
      // With no status filter DV360 leaves out archived entities, so "all" names every status.
      return '(entityStatus="ENTITY_STATUS_ACTIVE" OR entityStatus="ENTITY_STATUS_PAUSED" OR entityStatus="ENTITY_STATUS_DRAFT" OR entityStatus="ENTITY_STATUS_ARCHIVED")';
  }
}
const and = (...parts: (string | undefined | false)[]) => parts.filter(Boolean).join(' AND ') || undefined;

// ---------------- Partners & advertisers ----------------

export async function dv360ListPartners(token: string) {
  const { items } = await listAll(token, '/partners', 'partners');
  return items.map((p) => ({
    partner_id: p.partnerId,
    name: p.displayName,
    status: status(p.entityStatus),
    currency: p.generalConfig?.currencyCode ?? null,
  }));
}

export async function dv360ListAdvertisers(token: string, partnerId?: string, max = 20_000) {
  const partners: { partner_id: string; name: string | null }[] = partnerId ? [{ partner_id: id(partnerId), name: null }] : await dv360ListPartners(token);
  const skipped: { partner_id: string; error: string }[] = [];
  const lists = await mapLimit(partners, 4, async (p) => {
    try {
      const { items } = await listAll(token, '/advertisers', 'advertisers', { partnerId: p.partner_id }, max);
      return items.map((a) => ({
        advertiser_id: a.advertiserId,
        name: a.displayName,
        status: status(a.entityStatus),
        currency: a.generalConfig?.currencyCode ?? null,
        time_zone: a.generalConfig?.timeZone ?? null,
        domain: a.generalConfig?.domainUrl ?? null,
        partner_id: a.partnerId ?? p.partner_id,
        partner_name: p.name,
      }));
    } catch (err) {
      if (err instanceof ProviderError && err.reconnect) throw err;
      skipped.push({ partner_id: p.partner_id, error: (err as Error).message });
      return [];
    }
  });
  return { advertisers: lists.flat().slice(0, max), partners_checked: partners.length, ...(skipped.length ? { skipped_partners: skipped } : {}) };
}

/** Advertisers as dashboard "ad accounts" (cached on the connection). */
export async function dv360ListAccounts(token: string) {
  const { advertisers } = await dv360ListAdvertisers(token);
  return advertisers
    .filter((a) => a.status !== 'ARCHIVED')
    .map((a) => ({
      id: String(a.advertiser_id),
      name: a.name ?? `Advertiser ${a.advertiser_id}`,
      currency: a.currency ?? '',
      status: a.status === 'ACTIVE' ? 'ACTIVE' : String(a.status ?? ''),
      ...(a.partner_name ? { business: `Partner ${a.partner_name}` } : a.partner_id ? { business: `Partner ${a.partner_id}` } : {}),
    }));
}

// ---------------- Campaign structure ----------------

/** Which slice of a list to return, and for whom (the page cache is per user). */
export interface PageOpts {
  scope: string;
  offset?: number;
  limit?: number;
  nameContains?: string;
}

/**
 * Pages already fetched from DV360, per user + list + filter, kept for 10 minutes. DV360 returns 200 items
 * per ~3 s page and can't filter by name, so paging through a long list or searching it again reuses
 * what was already downloaded, and a long scan continues where the previous call stopped.
 */
interface Cursor {
  items: any[];
  next?: string;
  done: boolean;
  at: number;
  lock: Promise<unknown>;
}
const listCache = new Map<string, Cursor>();
const LIST_TTL_MS = 10 * 60_000;
const SCAN_BUDGET_MS = 80_000;

async function fetchUntil(token: string, cacheKey: string, path: string, key: string, params: Record<string, string | undefined>, enough: (items: any[]) => boolean) {
  let c = listCache.get(cacheKey);
  if (!c || Date.now() - c.at > LIST_TTL_MS) {
    c = { items: [], done: false, at: Date.now(), lock: Promise.resolve() };
    listCache.set(cacheKey, c);
    if (listCache.size > 300) listCache.delete(listCache.keys().next().value!); // drop the oldest
  }
  const cur = c;
  const work = cur.lock.then(async () => {
    const started = Date.now();
    while (!cur.done && !enough(cur.items) && Date.now() - started < SCAN_BUDGET_MS) {
      const q = new URLSearchParams();
      for (const [k, v] of Object.entries({ ...params, pageSize: '200', pageToken: cur.next })) if (v) q.set(k, v);
      const body = await dv(token, `${path}?${q}`);
      cur.items.push(...(body[key] ?? []));
      cur.next = body.nextPageToken;
      cur.done = !cur.next;
    }
  });
  cur.lock = work.catch(() => {});
  await work;
  return cur;
}

/** One page of a DV360 list: offset/limit over everything (optionally only names containing some text). */
async function listPage<T>(token: string, page: PageOpts, path: string, key: string, params: Record<string, string | undefined>, view: (x: any) => T) {
  const offset = page.offset ?? 0;
  const limit = page.limit ?? 200;
  const needle = page.nameContains?.trim().toLowerCase();
  const match = (x: any) => !needle || String(x.displayName ?? '').toLowerCase().includes(needle);
  const want = offset + limit + 1; // one extra tells us whether there is more
  const c = await fetchUntil(token, JSON.stringify([page.scope, path, params]), path, key, params, (items) =>
    (needle ? items.filter(match).length : items.length) >= want,
  );
  const all = needle ? c.items.filter(match) : c.items;
  const items = all.slice(offset, offset + limit);
  const more = all.length > offset + limit || !c.done;
  return {
    total: c.done ? all.length : null,
    offset,
    returned: items.length,
    next_offset: more ? offset + items.length : null,
    ...(c.done
      ? {}
      : {
          note:
            items.length < limit
              ? `Still reading from DV360 (${c.items.length} scanned so far). Call again with the same arguments and offset ${offset + items.length} to continue.`
              : `More available: call again with offset ${offset + items.length}. The total is shown once the whole list has been read.`,
        }),
    items: items.map(view),
  };
}

const withKey = <K extends string, T>(k: K, p: { items: T[] } & Record<string, unknown>) => {
  const { items, ...rest } = p;
  return { ...rest, [k]: items } as Omit<typeof p, 'items'> & Record<K, T[]>;
};

export async function dv360ListCampaigns(token: string, advertiserId: string, s: StatusFilter | undefined, page: PageOpts) {
  const a = id(advertiserId);
  const p = await listPage(token, page, `/advertisers/${a}/campaigns`, 'campaigns', { filter: statusFilter(s) }, (c) => ({
    campaign_id: c.campaignId,
    name: c.displayName,
    status: status(c.entityStatus),
    goal: c.campaignGoal?.campaignGoalType ?? null,
    kpi: c.campaignGoal?.performanceGoal ?? null,
    start: date(c.campaignFlight?.plannedDates?.startDate),
    end: date(c.campaignFlight?.plannedDates?.endDate),
    planned_spend: micros(c.campaignFlight?.plannedSpendAmountMicros),
    budgets: (c.campaignBudgets ?? []).map((b: any) => ({ name: b.displayName, amount: micros(b.budgetAmountMicros), unit: b.budgetUnit, start: date(b.dateRange?.startDate), end: date(b.dateRange?.endDate) })),
    frequency_cap: c.frequencyCap ?? null,
  }));
  return { advertiser_id: a, ...withKey('campaigns', p) };
}

export async function dv360ListInsertionOrders(token: string, advertiserId: string, opts: { campaignId?: string; status?: StatusFilter }, page: PageOpts) {
  const a = id(advertiserId);
  const filter = and(opts.campaignId && `campaignId="${id(opts.campaignId)}"`, statusFilter(opts.status));
  const p = await listPage(token, page, `/advertisers/${a}/insertionOrders`, 'insertionOrders', { filter }, (io) => ({
    insertion_order_id: io.insertionOrderId,
    campaign_id: io.campaignId,
    name: io.displayName,
    status: status(io.entityStatus),
    type: io.insertionOrderType ?? null,
    optimization_objective: io.optimizationObjective ?? null,
    kpi: io.kpi ?? null,
    pacing: io.pacing ?? null,
    bid_strategy: io.bidStrategy ?? null,
    budget_unit: io.budget?.budgetUnit ?? null,
    budget_segments: (io.budget?.budgetSegments ?? []).map((b: any) => ({ amount: micros(b.budgetAmountMicros), start: date(b.dateRange?.startDate), end: date(b.dateRange?.endDate), description: b.description })),
  }));
  return { advertiser_id: a, ...withKey('insertion_orders', p) };
}

function lineItemView(li: any) {
  return {
    line_item_id: li.lineItemId,
    insertion_order_id: li.insertionOrderId,
    campaign_id: li.campaignId,
    name: li.displayName,
    status: status(li.entityStatus),
    type: li.lineItemType,
    flight: li.flight?.flightDateType === 'LINE_ITEM_FLIGHT_DATE_TYPE_CUSTOM' ? { start: date(li.flight?.dateRange?.startDate), end: date(li.flight?.dateRange?.endDate) } : 'inherits insertion order',
    budget_type: li.budget?.budgetAllocationType ?? null,
    budget_max_amount: micros(li.budget?.maxAmount),
    pacing: li.pacing ?? null,
    fixed_bid: micros(li.bidStrategy?.fixedBid?.bidAmountMicros),
    bid_strategy: li.bidStrategy ?? null,
    warnings: li.warningMessages ?? undefined,
  };
}

export async function dv360ListLineItems(token: string, advertiserId: string, opts: { insertionOrderId?: string; campaignId?: string; status?: StatusFilter }, page: PageOpts) {
  const a = id(advertiserId);
  const filter = and(
    opts.insertionOrderId && `insertionOrderId="${id(opts.insertionOrderId)}"`,
    opts.campaignId && `campaignId="${id(opts.campaignId)}"`,
    statusFilter(opts.status),
  );
  const p = await listPage(token, page, `/advertisers/${a}/lineItems`, 'lineItems', { filter }, lineItemView);
  return { advertiser_id: a, ...withKey('line_items', p) };
}

export async function dv360GetLineItem(token: string, advertiserId: string, lineItemId: string) {
  const a = id(advertiserId);
  const l = id(lineItemId);
  const [li, targeting] = await Promise.all([
    dv(token, `/advertisers/${a}/lineItems/${l}`),
    listAll(token, `/advertisers/${a}/lineItems:bulkListAssignedTargetingOptions`, 'lineItemAssignedTargetingOptions', { lineItemIds: l }, 5000).catch((err) => {
      if (err instanceof ProviderError && err.reconnect) throw err;
      return { items: [] as any[], truncated: false, error: (err as Error).message };
    }),
  ]);
  const byType: Record<string, unknown[]> = {};
  for (const t of targeting.items) {
    const o = t.assignedTargetingOption ?? t;
    // Some entries carry the type only in their resource name (…/targetingTypes/TARGETING_TYPE_X/…).
    const type = String(o.targetingType ?? /targetingTypes\/([A-Z0-9_]+)/.exec(o.name ?? '')?.[1] ?? 'UNKNOWN').replace(/^TARGETING_TYPE_/, '');
    const { name: _n, assignedTargetingOptionId: _i, targetingType: _t, ...details } = o;
    (byType[type] ??= []).push(details);
  }
  return {
    advertiser_id: a,
    ...lineItemView(li),
    targeting: byType,
    ...('error' in targeting ? { targeting_error: targeting.error } : {}),
    raw: li,
    note: 'Money values are in the advertiser currency (converted from micros). "raw" is the full API object, where *Micros fields are millionths.',
  };
}

export async function dv360ListCreatives(token: string, advertiserId: string, s: StatusFilter | undefined, page: PageOpts) {
  const a = id(advertiserId);
  // Creatives are only ACTIVE or ARCHIVED, and the filter allows a single entityStatus condition.
  const filter = s === 'all' ? undefined : s === 'paused' ? 'entityStatus="ENTITY_STATUS_ARCHIVED"' : 'entityStatus="ENTITY_STATUS_ACTIVE"';
  const p = await listPage(token, page, `/advertisers/${a}/creatives`, 'creatives', { filter, orderBy: 'createTime desc' }, (c) => ({
    creative_id: c.creativeId,
    name: c.displayName,
    status: status(c.entityStatus),
    type: c.creativeType,
    hosting: c.hostingSource,
    size: c.dimensions ? `${c.dimensions.widthPixels}x${c.dimensions.heightPixels}` : null,
    review: c.reviewStatus?.approvalStatus ?? null,
    line_item_ids: c.lineItemIds ?? undefined,
    updated: c.updateTime,
  }));
  return { advertiser_id: a, ...withKey('creatives', p) };
}

export async function dv360ListAdGroups(token: string, advertiserId: string, lineItemId: string | undefined, page: PageOpts) {
  const a = id(advertiserId);
  const p = await listPage(token, page, `/advertisers/${a}/adGroups`, 'adGroups', { filter: lineItemId ? `lineItemId="${id(lineItemId)}"` : undefined }, (g) => ({
    ad_group_id: g.adGroupId,
    line_item_id: g.lineItemId,
    name: g.displayName,
    status: status(g.entityStatus),
    format: g.adGroupFormat,
    bid_strategy: g.bidStrategy ?? null,
  }));
  return { advertiser_id: a, ...withKey('ad_groups', p) };
}

// ---------------- Changes ----------------

const ENTITY_PATH = { campaign: 'campaigns', insertion_order: 'insertionOrders', line_item: 'lineItems' } as const;
export type EntityType = keyof typeof ENTITY_PATH;

export async function dv360SetStatus(token: string, advertiserId: string, type: EntityType, entityId: string, to: 'active' | 'paused') {
  const path = `/advertisers/${id(advertiserId)}/${ENTITY_PATH[type]}/${id(entityId)}`;
  const before = await dv(token, path);
  const want = to === 'active' ? 'ENTITY_STATUS_ACTIVE' : 'ENTITY_STATUS_PAUSED';
  if (before.entityStatus === want) return { changed: false, entity_type: type, id: id(entityId), name: before.displayName, status: status(want) };
  const after = await dv(token, `${path}?updateMask=entityStatus`, { method: 'PATCH', body: JSON.stringify({ entityStatus: want }) });
  return { changed: true, entity_type: type, id: id(entityId), name: after.displayName, before: status(before.entityStatus), after: status(after.entityStatus) };
}

export async function dv360UpdateLineItem(token: string, advertiserId: string, lineItemId: string, change: { budgetMaxAmount?: number; fixedBid?: number }) {
  const path = `/advertisers/${id(advertiserId)}/lineItems/${id(lineItemId)}`;
  const li = await dv(token, path);
  const mask: string[] = [];
  const body: any = {};
  if (change.budgetMaxAmount !== undefined) {
    if (li.budget?.budgetAllocationType !== 'LINE_ITEM_BUDGET_ALLOCATION_TYPE_FIXED')
      throw new ProviderError(
        `This line item's budget is ${li.budget?.budgetAllocationType ?? 'not set'}, not a fixed amount, so its budget can't be set here. Change the insertion order budget in DV360 instead.`,
      );
    body.budget = { maxAmount: String(Math.round(change.budgetMaxAmount * 1e6)) };
    mask.push('budget.maxAmount');
  }
  if (change.fixedBid !== undefined) {
    if (!li.bidStrategy?.fixedBid)
      throw new ProviderError('This line item does not use a fixed bid (it uses an automated bid strategy), so a fixed bid cannot be set.');
    body.bidStrategy = { fixedBid: { bidAmountMicros: String(Math.round(change.fixedBid * 1e6)) } };
    mask.push('bidStrategy.fixedBid.bidAmountMicros');
  }
  if (!mask.length) throw new ProviderError('Nothing to change: give budget_max_amount and/or fixed_bid.');
  const after = await dv(token, `${path}?updateMask=${encodeURIComponent(mask.join(','))}`, { method: 'PATCH', body: JSON.stringify(body) });
  return {
    line_item_id: id(lineItemId),
    name: after.displayName,
    before: { budget_max_amount: micros(li.budget?.maxAmount), fixed_bid: micros(li.bidStrategy?.fixedBid?.bidAmountMicros) },
    after: { budget_max_amount: micros(after.budget?.maxAmount), fixed_bid: micros(after.bidStrategy?.fixedBid?.bidAmountMicros) },
  };
}

// ---------------- Reports (Bid Manager v2) ----------------

/** Friendly names → Bid Manager filters. Raw FILTER_* / METRIC_* names are passed through as-is. */
const BREAKDOWNS: Record<string, string[]> = {
  date: ['FILTER_DATE'],
  advertiser: ['FILTER_ADVERTISER', 'FILTER_ADVERTISER_NAME', 'FILTER_ADVERTISER_CURRENCY'],
  campaign: ['FILTER_MEDIA_PLAN', 'FILTER_MEDIA_PLAN_NAME'],
  insertion_order: ['FILTER_INSERTION_ORDER', 'FILTER_INSERTION_ORDER_NAME'],
  line_item: ['FILTER_LINE_ITEM', 'FILTER_LINE_ITEM_NAME'],
  creative: ['FILTER_CREATIVE_ID', 'FILTER_CREATIVE'],
  device: ['FILTER_DEVICE_TYPE'],
  country: ['FILTER_COUNTRY'],
  exchange: ['FILTER_EXCHANGE'],
};
const METRICS: Record<string, string> = {
  impressions: 'METRIC_IMPRESSIONS',
  clicks: 'METRIC_CLICKS',
  ctr: 'METRIC_CTR',
  conversions: 'METRIC_TOTAL_CONVERSIONS',
  media_cost: 'METRIC_MEDIA_COST_ADVERTISER',
  total_media_cost: 'METRIC_TOTAL_MEDIA_COST_ADVERTISER',
  revenue: 'METRIC_REVENUE_ADVERTISER',
  viewable_impressions: 'METRIC_ACTIVE_VIEW_VIEWABLE_IMPRESSIONS',
  video_completions: 'METRIC_RICH_MEDIA_VIDEO_COMPLETIONS',
};
export const REPORT_BREAKDOWNS = Object.keys(BREAKDOWNS);
export const REPORT_METRICS = Object.keys(METRICS);
export const DEFAULT_METRICS = ['impressions', 'clicks', 'ctr', 'conversions', 'media_cost', 'revenue'];

export interface ReportRequest {
  advertiserIds: string[];
  campaignIds?: string[];
  insertionOrderIds?: string[];
  lineItemIds?: string[];
  range?: string;
  startDate?: string;
  endDate?: string;
  breakdowns: string[];
  metrics: string[];
  waitSeconds: number;
  maxRows: number;
}

const ymd = (s: string) => {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
  if (!m) throw new ProviderError(`Dates must be YYYY-MM-DD, got "${s}"`);
  return { year: Number(m[1]), month: Number(m[2]), day: Number(m[3]) };
};

export async function dv360RunReport(token: string, r: ReportRequest) {
  // Bid Manager rejects cost/revenue metrics unless the advertiser currency is a dimension, so it's always included.
  const groupBys = [...new Set([...r.breakdowns.flatMap((b) => BREAKDOWNS[b] ?? [b]), 'FILTER_ADVERTISER_CURRENCY'])];
  const metrics = [...new Set(r.metrics.map((m) => METRICS[m] ?? m))];
  const filters = [
    ...r.advertiserIds.map((v) => ({ type: 'FILTER_ADVERTISER', value: id(v) })),
    ...(r.campaignIds ?? []).map((v) => ({ type: 'FILTER_MEDIA_PLAN', value: id(v) })),
    ...(r.insertionOrderIds ?? []).map((v) => ({ type: 'FILTER_INSERTION_ORDER', value: id(v) })),
    ...(r.lineItemIds ?? []).map((v) => ({ type: 'FILTER_LINE_ITEM', value: id(v) })),
  ];
  const dataRange =
    r.startDate || r.endDate
      ? { range: 'CUSTOM_DATES', customStartDate: ymd(r.startDate ?? r.endDate!), customEndDate: ymd(r.endDate ?? r.startDate!) }
      : { range: r.range ?? 'LAST_7_DAYS' };

  const q = await bm(token, '/queries', {
    method: 'POST',
    body: JSON.stringify({
      metadata: { title: `venxr ${new Date().toISOString()}`, dataRange, format: 'CSV' },
      params: { type: 'STANDARD', groupBys, filters, metrics },
      schedule: { frequency: 'ONE_TIME' },
    }),
  });
  const queryId = String(q.queryId);
  const run = await bm(token, `/queries/${queryId}:run?synchronous=false`, { method: 'POST', body: '{}' });
  const reportId = String(run.key?.reportId ?? '');
  return dv360GetReport(token, queryId, reportId, r.waitSeconds, r.maxRows);
}

/** Polls a report until it's done (or the wait runs out), then downloads and parses the CSV. */
export async function dv360GetReport(token: string, queryId: string, reportId: string, waitSeconds = 0, maxRows = 1000) {
  const deadline = Date.now() + waitSeconds * 1000;
  let report: any;
  for (let delay = 2000; ; delay = Math.min(delay * 1.5, 10_000)) {
    report = await bm(token, `/queries/${id(queryId)}/reports/${id(reportId)}`);
    const state = report.metadata?.status?.state;
    if (state === 'DONE' || state === 'FAILED' || Date.now() + delay > deadline) break;
    await new Promise((res) => setTimeout(res, delay));
  }
  const state = report.metadata?.status?.state;
  if (state === 'FAILED') {
    bm(token, `/queries/${id(queryId)}`, { method: 'DELETE' }).catch(() => {});
    throw new ProviderError(`The DV360 report failed to run (query ${queryId}, report ${reportId}).`);
  }
  if (state !== 'DONE')
    return {
      status: 'RUNNING',
      query_id: id(queryId),
      report_id: id(reportId),
      message: 'The report is still being generated by DV360. Call dv360_get_report with these IDs in a minute to get the results.',
    };

  const url = report.metadata?.googleCloudStoragePath;
  const csv = url ? await fetch(url, { signal: AbortSignal.timeout(60_000) }).then((r) => r.text()) : '';
  bm(token, `/queries/${id(queryId)}`, { method: 'DELETE' }).catch(() => {}); // one-off query, don't leave it behind
  const { rows, totals } = parseReportCsv(csv);
  return {
    status: 'DONE',
    date_range: report.metadata?.reportDataStartDate ? `${date(report.metadata.reportDataStartDate)} to ${date(report.metadata.reportDataEndDate)}` : undefined,
    row_count: rows.length,
    truncated: rows.length > maxRows,
    rows: rows.slice(0, maxRows),
    ...(totals ? { totals } : {}),
    note: 'Cost and revenue are in the advertiser currency.',
  };
}

/** Bid Manager CSVs: header, data rows, a totals row (blank dimensions), then a blank line and report metadata. */
function parseReportCsv(csv: string) {
  const lines = csv.replace(/\r/g, '').split('\n');
  const end = lines.findIndex((l, i) => i > 0 && l.trim() === '');
  const table = (end === -1 ? lines : lines.slice(0, end)).filter((l) => l.length).map(splitCsv);
  if (!table.length) return { rows: [] as Record<string, string>[], totals: null };
  const [header, ...data] = table;
  const toObj = (cells: string[]) => Object.fromEntries(header!.map((h, i) => [h, cells[i] ?? '']));
  const last = data[data.length - 1];
  const isTotals = last && last[0] === '' && data.length > 0;
  return { rows: (isTotals ? data.slice(0, -1) : data).map(toObj), totals: isTotals ? toObj(last) : null };
}

function splitCsv(line: string): string[] {
  const out: string[] = [];
  let cur = '';
  let quoted = false;
  for (let i = 0; i < line.length; i++) {
    const ch = line[i];
    if (quoted) {
      if (ch === '"' && line[i + 1] === '"') (cur += '"'), i++;
      else if (ch === '"') quoted = false;
      else cur += ch;
    } else if (ch === '"') quoted = true;
    else if (ch === ',') out.push(cur), (cur = '');
    else cur += ch;
  }
  out.push(cur);
  return out;
}
