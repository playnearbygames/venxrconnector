import { inflateRawSync } from 'node:zlib';
import { ProviderError, readJson } from './common.js';

/**
 * DV360 Structured Data Files (SDF): DV360's bulk export of an advertiser's campaigns, insertion orders,
 * line items and YouTube ad groups, with every setting as a CSV column (budget segments, pacing, bidding,
 * frequency caps, targeting…). Flow: create an sdfdownloadtask → poll the operation → download the zip →
 * read the CSVs in memory (nothing is written to disk) → return the rows.
 */

const DV = 'https://displayvideo.googleapis.com/v4';
const DOWNLOAD = 'https://displayvideo.googleapis.com/download';

export const SDF_FILES = ['campaigns', 'insertion_orders', 'line_items', 'ad_groups'] as const;
export type SdfFile = (typeof SDF_FILES)[number];
const FILE_TYPE: Record<SdfFile, string> = {
  campaigns: 'FILE_TYPE_CAMPAIGN',
  insertion_orders: 'FILE_TYPE_INSERTION_ORDER',
  line_items: 'FILE_TYPE_LINE_ITEM',
  ad_groups: 'FILE_TYPE_AD_GROUP',
};

async function dv(token: string, url: string, init: RequestInit = {}) {
  const res = await fetch(url, {
    ...init,
    headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json', ...(init.headers ?? {}) },
    signal: AbortSignal.timeout(60_000),
  });
  const body = await readJson(res);
  if (!res.ok) {
    const e = body?.error ?? {};
    throw new ProviderError(`DV360 API error${e.status ? ` (${e.status})` : ''}: ${e.message ?? body?.raw ?? `HTTP ${res.status}`}`, res.status === 401);
  }
  return body;
}

const digits = (v: unknown) => String(v ?? '').replace(/\D/g, '');

export interface SdfRequest {
  advertiserId: string;
  files: SdfFile[];
  campaignIds?: string[];
  insertionOrderIds?: string[];
  lineItemIds?: string[];
  /** e.g. "SDF_VERSION_11"; default: the version configured on the advertiser/partner. */
  version?: string;
}

/** Starts an SDF export. Returns the operation name to poll. */
export async function sdfStart(token: string, r: SdfRequest): Promise<string> {
  const [filterType, filterIds] = r.lineItemIds?.length
    ? ['FILTER_TYPE_LINE_ITEM_ID', r.lineItemIds]
    : r.insertionOrderIds?.length
      ? ['FILTER_TYPE_INSERTION_ORDER_ID', r.insertionOrderIds]
      : r.campaignIds?.length
        ? ['FILTER_TYPE_CAMPAIGN_ID', r.campaignIds]
        : ['FILTER_TYPE_NONE', []];
  const op = await dv(token, `${DV}/sdfdownloadtasks`, {
    method: 'POST',
    body: JSON.stringify({
      version: r.version ?? 'SDF_VERSION_UNSPECIFIED',
      advertiserId: digits(r.advertiserId),
      parentEntityFilter: {
        fileType: r.files.map((f) => FILE_TYPE[f]),
        filterType,
        ...(filterIds.length ? { filterIds: filterIds.map(digits) } : {}),
      },
    }),
  });
  if (!op.name) throw new ProviderError('DV360 did not return an SDF task.');
  return String(op.name);
}

/** Polls the operation until it finishes or the wait runs out. Returns the media resource name when done. */
export async function sdfWait(token: string, operation: string, waitSeconds: number): Promise<{ done: false } | { done: true; resourceName: string; version?: string }> {
  if (!/^sdfdownloadtasks\/operations\/[\w-]+$/.test(operation)) throw new ProviderError(`Not an SDF operation name: "${operation}"`);
  const deadline = Date.now() + waitSeconds * 1000;
  for (let delay = 3000; ; delay = Math.min(delay * 1.4, 10_000)) {
    const op = await dv(token, `${DV}/${operation}`);
    if (op.done) {
      if (op.error) throw new ProviderError(`The SDF export failed: ${op.error.message ?? JSON.stringify(op.error)}`);
      const resourceName: string | undefined = op.response?.resourceName ?? findMediaName(op);
      if (!resourceName) throw new ProviderError('The SDF export finished but DV360 returned no file to download.');
      return { done: true, resourceName, version: op.metadata?.version };
    }
    if (Date.now() + delay > deadline) return { done: false };
    await new Promise((res) => setTimeout(res, delay));
  }
}

function findMediaName(node: unknown): string | undefined {
  if (typeof node === 'string') return node.startsWith('sdfdownloadtasks/media/') ? node : undefined;
  if (node && typeof node === 'object') for (const v of Object.values(node)) { const f = findMediaName(v); if (f) return f; }
  return undefined;
}

/** Downloads the export and returns each CSV as parsed rows, keyed by SDF file. */
export async function sdfDownload(
  token: string,
  resourceName: string,
): Promise<{ files: Partial<Record<SdfFile, SdfTable>>; skipped: Partial<Record<SdfFile, SdfTable>>; other: string[] }> {
  const res = await fetch(`${DOWNLOAD}/${resourceName}?alt=media`, {
    headers: { authorization: `Bearer ${token}` },
    signal: AbortSignal.timeout(120_000),
  });
  if (!res.ok) throw new ProviderError(`Could not download the SDF file (HTTP ${res.status}).`, res.status === 401);
  const buf = Buffer.from(await res.arrayBuffer());
  const entries = buf.readUInt32LE(0) === 0x04034b50 ? unzip(buf) : [{ name: 'SDF.csv', data: buf }];
  const files: Partial<Record<SdfFile, SdfTable>> = {};
  const skipped: Partial<Record<SdfFile, SdfTable>> = {};
  const other: string[] = [];
  for (const e of entries) {
    const kind = fileKind(e.name.replace(/skipped/i, ''));
    const table = () => parseCsv(e.data.toString('utf8').replace(/^﻿/, ''));
    // "SDF-InsertionOrders-Skipped.csv": entities SDF can't represent (e.g. reservation IOs), with a Reason column.
    if (kind && /skipped/i.test(e.name)) skipped[kind] = table();
    else if (kind) files[kind] = table();
    else other.push(e.name);
  }
  return { files, skipped, other };
}

/** "SDF-LineItems.csv", "SDF-InsertionOrders.csv", "SDF-Campaigns.csv", "SDF-AdGroups.csv". */
function fileKind(name: string): SdfFile | null {
  const n = name.toLowerCase().replace(/[^a-z]/g, '');
  if (n.includes('skipped')) return null;
  if (n.includes('insertionorder')) return 'insertion_orders';
  if (n.includes('lineitem')) return 'line_items';
  if (n.includes('adgroupad')) return null; // ads inside ad groups: not requested
  if (n.includes('adgroup')) return 'ad_groups';
  if (n.includes('campaign')) return 'campaigns';
  return null;
}

// ---------------- CSV → rows ----------------

export interface SdfTable {
  columns: string[];
  rows: Record<string, string>[];
}

function parseCsv(text: string): SdfTable {
  const records: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"' && text[i + 1] === '"') (cell += '"'), i++;
      else if (ch === '"') quoted = false;
      else cell += ch;
    } else if (ch === '"') quoted = true;
    else if (ch === ',') row.push(cell), (cell = '');
    else if (ch === '\n' || ch === '\r') {
      if (ch === '\r' && text[i + 1] === '\n') i++;
      row.push(cell), (cell = '');
      if (row.some((c) => c !== '')) records.push(row);
      row = [];
    } else cell += ch;
  }
  if (cell !== '' || row.length) row.push(cell), records.push(row);
  const [columns = [], ...data] = records;
  return { columns, rows: data.map((r) => Object.fromEntries(columns.map((c, i) => [c, r[i] ?? '']))) };
}

// ---------------- Minimal zip reader (stored + deflate), in memory ----------------

function unzip(buf: Buffer): { name: string; data: Buffer }[] {
  let eocd = -1;
  for (let i = buf.length - 22; i >= Math.max(0, buf.length - 65_557); i--)
    if (buf.readUInt32LE(i) === 0x06054b50) {
      eocd = i;
      break;
    }
  if (eocd < 0) throw new ProviderError('The SDF download is not a valid zip file.');
  const count = buf.readUInt16LE(eocd + 10);
  let p = buf.readUInt32LE(eocd + 16);
  const out: { name: string; data: Buffer }[] = [];
  for (let n = 0; n < count; n++) {
    if (buf.readUInt32LE(p) !== 0x02014b50) throw new ProviderError('The SDF zip file is damaged.');
    const method = buf.readUInt16LE(p + 10);
    const size = buf.readUInt32LE(p + 20);
    const nameLen = buf.readUInt16LE(p + 28);
    const extraLen = buf.readUInt16LE(p + 30);
    const commentLen = buf.readUInt16LE(p + 32);
    const local = buf.readUInt32LE(p + 42);
    const name = buf.toString('utf8', p + 46, p + 46 + nameLen);
    p += 46 + nameLen + extraLen + commentLen;
    if (name.endsWith('/')) continue;
    const start = local + 30 + buf.readUInt16LE(local + 26) + buf.readUInt16LE(local + 28);
    const raw = buf.subarray(start, start + size);
    if (method === 0) out.push({ name, data: Buffer.from(raw) });
    else if (method === 8) out.push({ name, data: inflateRawSync(raw) });
    else throw new ProviderError(`The SDF zip uses an unsupported compression method (${method}).`);
  }
  return out;
}
