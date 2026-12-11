import { z } from 'zod';
import { googleAccessToken } from '../connections.js';
import {
  DEFAULT_METRICS,
  REPORT_BREAKDOWNS,
  REPORT_METRICS,
  dv360GetLineItem,
  dv360GetReport,
  dv360ListAdGroups,
  dv360ListAdvertisers,
  dv360ListCampaigns,
  dv360ListCreatives,
  dv360ListInsertionOrders,
  dv360ListLineItems,
  dv360ListPartners,
  dv360RunReport,
  dv360SetStatus,
  dv360UpdateLineItem,
} from '../providers/dv360.js';
import { SDF_FILES, type SdfFile, type SdfTable, sdfDownload, sdfStart, sdfWait } from '../providers/sdf.js';
import { type LocalTool, type McpContext, UserActionRequired, localTool, requireConnection, withConnection } from './common.js';

const LABEL = 'Display & Video 360';

/** Runs fn with a fresh access token for the user's DV360 connection. */
async function withDv360<T>(ctx: McpContext, fn: (token: string) => Promise<T>): Promise<T> {
  const conn = await requireConnection(ctx.userId, 'dv360', LABEL);
  return withConnection(conn, LABEL, async () => fn(await googleAccessToken(conn)));
}

const advertiserId = z.string().min(1).describe('DV360 advertiser ID, e.g. "1234567". Get it from dv360_list_advertisers.');
const statusArg = z
  .enum(['running_or_paused', 'active', 'paused', 'all'])
  .optional()
  .describe('Which entities to return. Default running_or_paused (active, paused and draft; excludes archived).');
/** Paging for list tools: every item is reachable (no fixed cap) by stepping through offsets. */
const paging = {
  limit: z.number().int().min(1).max(1000).optional().describe('Items per call (default 200, max 1000).'),
  offset: z.number().int().min(0).optional().describe('Skip this many items: pass next_offset from the previous result to get the next page.'),
  name_contains: z.string().optional().describe('Only items whose name contains this text (case-insensitive), e.g. "Lux" or "MAY2026".'),
};
const PAGING_NOTE =
  ' Returns up to `limit` items; when next_offset is not null, call again with offset=next_offset to get the rest (total is shown once the whole list has been read). ' +
  'Pages already read are cached for 10 minutes, so paging and repeated searches are fast.';
const pageOf = (ctx: McpContext, a: any) => ({ scope: ctx.userId, offset: a.offset, limit: a.limit, nameContains: a.name_contains });

const WRITE = { readOnlyHint: false, destructiveHint: true, idempotentHint: true, openWorldHint: true };

export const DV360_TOOLS: LocalTool[] = [
  localTool(
    'dv360_list_partners',
    'dv360',
    { title: 'List DV360 partners', description: 'Lists the Display & Video 360 partners the signed-in user can access.' },
    {},
    (ctx) => withDv360(ctx, async (t) => ({ partners: await dv360ListPartners(t) })),
  ),
  localTool(
    'dv360_list_advertisers',
    'dv360',
    {
      title: 'List DV360 advertisers',
      description:
        'Lists Display & Video 360 advertisers (the DV360 equivalent of ad accounts) with currency and time zone. With no partner_id, lists advertisers across every partner the user can access.',
    },
    { partner_id: z.string().optional().describe('Limit to one partner.') },
    (ctx, a) => withDv360(ctx, (t) => dv360ListAdvertisers(t, a.partner_id)),
  ),
  localTool(
    'dv360_list_campaigns',
    'dv360',
    { title: 'List DV360 campaigns', description: 'Lists campaigns for a DV360 advertiser: goal, KPI, flight dates, planned spend and campaign budgets.' + PAGING_NOTE },
    { advertiser_id: advertiserId, status: statusArg, ...paging },
    (ctx, a) => withDv360(ctx, (t) => dv360ListCampaigns(t, a.advertiser_id, a.status, pageOf(ctx, a))),
  ),
  localTool(
    'dv360_list_insertion_orders',
    'dv360',
    { title: 'List DV360 insertion orders', description: 'Lists insertion orders for a DV360 advertiser, optionally for one campaign: budget segments, pacing, KPI and bid strategy.' + PAGING_NOTE },
    { advertiser_id: advertiserId, campaign_id: z.string().optional(), status: statusArg, ...paging },
    (ctx, a) => withDv360(ctx, (t) => dv360ListInsertionOrders(t, a.advertiser_id, { campaignId: a.campaign_id, status: a.status }, pageOf(ctx, a))),
  ),
  localTool(
    'dv360_list_line_items',
    'dv360',
    { title: 'List DV360 line items', description: 'Lists line items for a DV360 advertiser, optionally for one insertion order or campaign: type, flight, budget, pacing and bid.' + PAGING_NOTE },
    { advertiser_id: advertiserId, insertion_order_id: z.string().optional(), campaign_id: z.string().optional(), status: statusArg, ...paging },
    (ctx, a) =>
      withDv360(ctx, (t) =>
        dv360ListLineItems(t, a.advertiser_id, { insertionOrderId: a.insertion_order_id, campaignId: a.campaign_id, status: a.status }, pageOf(ctx, a)),
      ),
  ),
  localTool(
    'dv360_get_line_item',
    'dv360',
    { title: 'Get a DV360 line item', description: 'Full details of one line item, including all of its targeting (audiences, geo, devices, inventory, brand safety and more).' },
    { advertiser_id: advertiserId, line_item_id: z.string().min(1) },
    (ctx, a) => withDv360(ctx, (t) => dv360GetLineItem(t, a.advertiser_id, a.line_item_id)),
  ),
  localTool(
    'dv360_list_creatives',
    'dv360',
    {
      title: 'List DV360 creatives',
      description:
        'Lists creatives for a DV360 advertiser (newest first) with type, size, hosting and review (approval) status. DV360 serves creatives slowly (~200 per 20 s), so keep limit small.' +
        PAGING_NOTE,
    },
    { advertiser_id: advertiserId, status: statusArg, ...paging },
    (ctx, a) => withDv360(ctx, (t) => dv360ListCreatives(t, a.advertiser_id, a.status, pageOf(ctx, a))),
  ),
  localTool(
    'dv360_list_ad_groups',
    'dv360',
    { title: 'List DV360 YouTube ad groups', description: 'Lists YouTube & partners ad groups for a DV360 advertiser, optionally for one line item.' + PAGING_NOTE },
    { advertiser_id: advertiserId, line_item_id: z.string().optional(), ...paging },
    (ctx, a) => withDv360(ctx, (t) => dv360ListAdGroups(t, a.advertiser_id, a.line_item_id, pageOf(ctx, a))),
  ),
  localTool(
    'dv360_run_report',
    'dv360',
    {
      title: 'Run a DV360 performance report',
      description:
        'Runs a Display & Video 360 performance report (impressions, clicks, CTR, conversions, cost, revenue…) for one or more advertisers, broken down by date, campaign, insertion order, line item, creative, device, country or exchange. ' +
        'Reports usually take 30 seconds to a few minutes. If it is not ready within wait_seconds, the result has status RUNNING with query_id and report_id: call dv360_get_report with them shortly after. ' +
        `Friendly metrics: ${REPORT_METRICS.join(', ')}. Raw Bid Manager METRIC_* and FILTER_* names are also accepted.`,
    },
    {
      advertiser_ids: z.array(z.string()).min(1).max(20).describe('Advertisers to report on.'),
      date_range: z
        .enum(['YESTERDAY', 'LAST_7_DAYS', 'LAST_14_DAYS', 'LAST_30_DAYS', 'LAST_90_DAYS', 'MONTH_TO_DATE', 'PREVIOUS_MONTH', 'QUARTER_TO_DATE', 'YEAR_TO_DATE'])
        .optional()
        .describe('Preset range (default LAST_7_DAYS). Ignored if start_date/end_date are given.'),
      start_date: z.string().optional().describe('YYYY-MM-DD'),
      end_date: z.string().optional().describe('YYYY-MM-DD'),
      breakdowns: z.array(z.string()).optional().describe(`Default ["campaign"]. Any of: ${REPORT_BREAKDOWNS.join(', ')}.`),
      metrics: z.array(z.string()).optional().describe(`Default ${JSON.stringify(DEFAULT_METRICS)}.`),
      campaign_ids: z.array(z.string()).optional(),
      insertion_order_ids: z.array(z.string()).optional(),
      line_item_ids: z.array(z.string()).optional(),
      wait_seconds: z.number().int().min(0).max(110).optional().describe('How long to wait for the report (default 90).'),
      max_rows: z.number().int().min(1).max(5000).optional().describe('Default 1000.'),
    },
    (ctx, a) =>
      withDv360(ctx, (t) =>
        dv360RunReport(t, {
          advertiserIds: a.advertiser_ids,
          campaignIds: a.campaign_ids,
          insertionOrderIds: a.insertion_order_ids,
          lineItemIds: a.line_item_ids,
          range: a.date_range,
          startDate: a.start_date,
          endDate: a.end_date,
          breakdowns: a.breakdowns?.length ? a.breakdowns : ['campaign'],
          metrics: a.metrics?.length ? a.metrics : DEFAULT_METRICS,
          waitSeconds: a.wait_seconds ?? 90,
          maxRows: a.max_rows ?? 1000,
        }),
      ),
  ),
  localTool(
    'dv360_get_report',
    'dv360',
    { title: 'Get a DV360 report result', description: 'Fetches the result of a report started by dv360_run_report that was still RUNNING.' },
    {
      query_id: z.string().min(1),
      report_id: z.string().min(1),
      wait_seconds: z.number().int().min(0).max(110).optional().describe('Default 60.'),
      max_rows: z.number().int().min(1).max(5000).optional(),
    },
    (ctx, a) => withDv360(ctx, (t) => dv360GetReport(t, a.query_id, a.report_id, a.wait_seconds ?? 60, a.max_rows ?? 1000)),
  ),
  localTool(
    'dv360_set_status',
    'dv360',
    {
      title: 'Pause or activate a DV360 campaign, insertion order or line item',
      description:
        'Sets a DV360 campaign, insertion order or line item to active or paused. Activating starts spending money. Always confirm the exact entity and change with the user first.',
      annotations: WRITE,
    },
    {
      advertiser_id: advertiserId,
      entity_type: z.enum(['campaign', 'insertion_order', 'line_item']),
      entity_id: z.string().min(1),
      status: z.enum(['active', 'paused']),
    },
    (ctx, a) => withDv360(ctx, (t) => dv360SetStatus(t, a.advertiser_id, a.entity_type, a.entity_id, a.status)),
  ),
  localTool(
    'dv360_update_line_item',
    'dv360',
    {
      title: 'Change a DV360 line item budget or bid',
      description:
        'Changes the fixed budget (max amount) and/or the fixed bid (CPM) of a DV360 line item, in the advertiser currency (e.g. 500 = 500.00). Changes live spend: always confirm the exact values with the user first.',
      annotations: WRITE,
    },
    {
      advertiser_id: advertiserId,
      line_item_id: z.string().min(1),
      budget_max_amount: z.number().positive().optional().describe('New fixed line item budget, in the advertiser currency.'),
      fixed_bid: z.number().positive().optional().describe('New fixed bid (CPM), in the advertiser currency.'),
    },
    (ctx, a) => withDv360(ctx, (t) => dv360UpdateLineItem(t, a.advertiser_id, a.line_item_id, { budgetMaxAmount: a.budget_max_amount, fixedBid: a.fixed_bid })),
  ),
];

// ============================================================================
// Structured Data File (SDF) export: every campaign / IO / line item setting in one go
// ============================================================================

/** Columns returned when detail = "summary" (those that exist in the file's SDF version; empty values dropped). */
const SUMMARY_COLUMNS: Record<SdfFile, string[]> = {
  campaigns: [
    'Campaign Id', 'Advertiser Id', 'Name', 'Status', 'Campaign Goal', 'Campaign Goal KPI', 'Campaign Goal KPI Value',
    'Creative Types', 'Campaign Budget', 'Campaign Start Date', 'Campaign End Date', 'Campaign Budget Segments',
    'Frequency Enabled', 'Frequency Exposures', 'Frequency Period', 'Frequency Amount',
  ],
  insertion_orders: [
    'Io Id', 'Campaign Id', 'Name', 'Status', 'Io Type', 'Io Subtype', 'Io Objective', 'Fees', 'Pacing', 'Pacing Rate',
    'Pacing Amount', 'Frequency Enabled', 'Frequency Exposures', 'Frequency Period', 'Frequency Amount', 'Kpi Type',
    'Kpi Value', 'Budget Type', 'Budget Segments', 'Auto Budget Allocation', 'Insertion Order Optimization',
    'Bid Strategy Type', 'Bid Strategy Value', 'Bid Strategy Unit', 'Bid Strategy Do Not Exceed',
  ],
  line_items: [
    'Line Item Id', 'Io Id', 'Io Name', 'Type', 'Subtype', 'Name', 'Status', 'Start Date', 'End Date', 'Budget Type',
    'Budget Amount', 'Pacing', 'Pacing Rate', 'Pacing Amount', 'Frequency Enabled', 'Frequency Exposures',
    'Frequency Period', 'Frequency Amount', 'Partner Revenue Model', 'Partner Revenue Amount', 'Bid Strategy Type',
    'Bid Strategy Value', 'Bid Strategy Unit', 'Bid Strategy Do Not Exceed', 'Creative Assignments',
    'Geography Targeting - Include', 'Geography Targeting - Exclude', 'Language Targeting - Include',
    'Device Targeting - Include', 'Audience Targeting - Include', 'Audience Targeting - Exclude',
    'Affinity & In Market Targeting - Include', 'Custom List Targeting', 'Environment Targeting', 'Inventory Source Targeting - Include',
    'Brand Safety Sensitivity Setting', 'Viewability Targeting Active View',
  ],
  ad_groups: ['Ad Group Id', 'Line Item Id', 'Line Item Name', 'Name', 'Status', 'Video Ad Format', 'Max Ad Duration', 'Bid Cost', 'Trueview Ad Source'],
};

const snake = (s: string) => s.toLowerCase().replace(/&/g, 'and').replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '');

/** Parsed SDFs for 15 minutes, so follow-up questions about the same advertiser don't re-export. */
const sdfCache = new Map<string, { at: number; files: Partial<Record<SdfFile, SdfTable>>; skipped: Partial<Record<SdfFile, SdfTable>>; version?: string }>();
const SDF_TTL_MS = 15 * 60_000;
/** Started-but-unfinished exports, so dv360_sdf_get_result knows what was asked for. */
const sdfPending = new Map<string, { key: string; userId: string }>();

const sdfArgs = {
  advertiser_id: advertiserId,
  include: z
    .array(z.enum(SDF_FILES))
    .optional()
    .describe('Which files to export. Default ["campaigns", "insertion_orders", "line_items"]. Add "ad_groups" for YouTube.'),
  campaign_ids: z.array(z.string()).optional().describe('Only these campaigns (and their IOs / line items).'),
  insertion_order_ids: z.array(z.string()).optional().describe('Only these insertion orders (and their line items).'),
  line_item_ids: z.array(z.string()).optional().describe('Only these line items.'),
  status: statusArg,
  name_contains: z.string().optional().describe('Only rows whose name contains this text (case-insensitive), e.g. "Lux" or "MAY2026".'),
  detail: z
    .enum(['summary', 'all'])
    .optional()
    .describe('summary (default): the key settings (budget, pacing, bidding, flight, frequency, main targeting). all: every non-empty SDF column.'),
  columns: z.array(z.string()).optional().describe('Exact SDF column names to return instead (e.g. ["Line Item Id","Name","Budget Amount"]). See available_columns in a previous result.'),
  max_rows: z.number().int().min(1).max(2000).optional().describe('Max rows per file (default 300).'),
  offset: z.number().int().min(0).optional().describe('Skip this many matching rows per file: pass next_offset from the previous result (served from the 15-minute cache).'),
  refresh: z.boolean().optional().describe('Ignore the 15-minute cache and export again.'),
};

const STATUS_KEEP: Record<string, (s: string) => boolean> = {
  running_or_paused: (s) => !/archived|deleted/i.test(s),
  active: (s) => /^active$/i.test(s),
  paused: (s) => /^paused$/i.test(s),
  all: () => true,
};

function shapeSdf(a: any, files: Partial<Record<SdfFile, SdfTable>>, version?: string, skipped: Partial<Record<SdfFile, SdfTable>> = {}) {
  const include: SdfFile[] = a.include?.length ? a.include : ['campaigns', 'insertion_orders', 'line_items'];
  const keep = STATUS_KEEP[a.status ?? 'running_or_paused']!;
  const max = a.max_rows ?? 300;
  const offset = a.offset ?? 0;
  let nextOffset: number | null = null;
  const out: Record<string, unknown> = { status: 'DONE', advertiser_id: String(a.advertiser_id).replace(/\D/g, ''), ...(version ? { sdf_version: version } : {}) };
  const counts: Record<string, unknown> = {};
  const available: Record<string, string[]> = {};
  for (const f of include) {
    const t = files[f];
    if (!t) {
      counts[f] = 'not in export';
      continue;
    }
    const wanted = a.columns?.length ? a.columns : a.detail === 'all' ? t.columns : SUMMARY_COLUMNS[f].filter((c) => t.columns.includes(c));
    const needle = a.name_contains?.toLowerCase();
    const rows = t.rows
      .filter((r) => keep(r['Status'] ?? ''))
      .filter((r) => !needle || (r['Name'] ?? '').toLowerCase().includes(needle))
      .map((r) => Object.fromEntries(wanted.filter((c: string) => r[c] !== undefined && r[c] !== '').map((c: string) => [snake(c), r[c]])));
    const slice = rows.slice(offset, offset + max);
    counts[f] = { total_in_file: t.rows.length, matching: rows.length, returned: slice.length, offset };
    if (rows.length > offset + max) nextOffset = offset + max;
    out[f] = slice;
    available[f] = t.columns;
  }
  out.counts = counts;
  out.next_offset = nextOffset;
  // Entities DV360 left out of the SDF (with its reason), so nothing goes missing silently.
  const skippedOut: Record<string, unknown> = {};
  for (const f of include) {
    const t = skipped[f];
    if (!t?.rows.length) continue;
    const reasons: Record<string, number> = {};
    for (const r of t.rows) reasons[r['Reason'] ?? 'unknown'] = (reasons[r['Reason'] ?? 'unknown'] ?? 0) + 1;
    const idCol = t.columns.find((c) => / Id$/.test(c)) ?? t.columns[0]!;
    skippedOut[f] = { count: t.rows.length, reasons, ids: t.rows.slice(0, 200).map((r) => r[idCol]) };
  }
  if (Object.keys(skippedOut).length)
    out.skipped_by_sdf = {
      ...skippedOut,
      note: 'DV360 cannot export these in SDF (e.g. reservation / programmatic guaranteed insertion orders). Use dv360_list_insertion_orders or dv360_list_line_items to see them.',
    };
  if (a.detail !== 'all' && !a.columns?.length) out.available_columns = available;
  out.note =
    'From DV360 Structured Data Files. Money values are in the advertiser currency. Budget segments are "(amount; start date; end date; …)" groups. ' +
    'Ask with detail="all" or columns=[…] for any other setting listed in available_columns. ' +
    'If next_offset is not null, more rows match: call again with offset=next_offset (same arguments) to page through every row.';
  return out;
}

const sdfKey = (userId: string, a: any) =>
  JSON.stringify([userId, String(a.advertiser_id).replace(/\D/g, ''), [...(a.include ?? ['campaigns', 'insertion_orders', 'line_items'])].sort(), a.campaign_ids ?? [], a.insertion_order_ids ?? [], a.line_item_ids ?? []]);

DV360_TOOLS.push(
  localTool(
    'dv360_sdf_export',
    'dv360',
    {
      title: 'Export DV360 campaigns, IOs and line items (SDF)',
      description:
        "Exports an advertiser's campaigns, insertion orders, line items (and optionally YouTube ad groups) through DV360 Structured Data Files, " +
        'giving every setting in one call: budgets and budget segments, pacing, bid strategy, flight dates, frequency caps, revenue model, creative assignments and targeting. ' +
        'Use it for full configuration questions or audits across many entities; for a quick list use dv360_list_* instead. ' +
        'An export takes ~20 s to a few minutes. If it is not ready within wait_seconds the result is status RUNNING with an operation: call dv360_sdf_get_result with it. ' +
        'Results are cached for 15 minutes, so follow-up questions about the same advertiser are instant.',
    },
    { ...sdfArgs, wait_seconds: z.number().int().min(0).max(110).optional().describe('How long to wait for the export (default 100).') },
    (ctx, a) =>
      withDv360(ctx, async (t) => {
        const key = sdfKey(ctx.userId, a);
        const hit = sdfCache.get(key);
        if (hit && !a.refresh && Date.now() - hit.at < SDF_TTL_MS) return { ...shapeSdf(a, hit.files, hit.version, hit.skipped), cached: true };
        const include: SdfFile[] = a.include?.length ? a.include : ['campaigns', 'insertion_orders', 'line_items'];
        const operation = await sdfStart(t, {
          advertiserId: a.advertiser_id,
          files: include,
          campaignIds: a.campaign_ids,
          insertionOrderIds: a.insertion_order_ids,
          lineItemIds: a.line_item_ids,
        });
        const w = await sdfWait(t, operation, a.wait_seconds ?? 100);
        if (!w.done) {
          sdfPending.set(operation, { key, userId: ctx.userId });
          return {
            status: 'RUNNING',
            operation,
            message: 'DV360 is still preparing the export. Call dv360_sdf_get_result with this operation (and the same advertiser_id) in about a minute.',
          };
        }
        const { files, skipped } = await sdfDownload(t, w.resourceName);
        sdfCache.set(key, { at: Date.now(), files, skipped, version: w.version });
        return shapeSdf(a, files, w.version, skipped);
      }),
  ),
  localTool(
    'dv360_sdf_get_result',
    'dv360',
    { title: 'Get a DV360 SDF export result', description: 'Fetches the result of a dv360_sdf_export that was still RUNNING. Pass the same advertiser_id and filters.' },
    { operation: z.string().min(1).describe('e.g. "sdfdownloadtasks/operations/123".'), ...sdfArgs, wait_seconds: z.number().int().min(0).max(110).optional().describe('Default 100.') },
    (ctx, a) =>
      withDv360(ctx, async (t) => {
        const pending = sdfPending.get(a.operation);
        if (pending && pending.userId !== ctx.userId) throw new UserActionRequired('That export belongs to another user.');
        const w = await sdfWait(t, a.operation, a.wait_seconds ?? 100);
        if (!w.done) return { status: 'RUNNING', operation: a.operation, message: 'Still preparing. Try again in a minute.' };
        const { files, skipped } = await sdfDownload(t, w.resourceName);
        sdfCache.set(pending?.key ?? sdfKey(ctx.userId, a), { at: Date.now(), files, skipped, version: w.version });
        sdfPending.delete(a.operation);
        return shapeSdf(a, files, w.version, skipped);
      }),
  ),
);
