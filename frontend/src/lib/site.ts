import type { Meta, PublicPlatform } from '../api/types.ts';
import { DEFAULT_PLANS } from './plans.ts';
import PLATFORMS from './platforms.json';

/** Build-time site defaults. Pre-rendered pages use these; /api/v1/meta refreshes them after hydration. */

const trimSlash = (s: string) => s.replace(/\/+$/, '');

export const BRAND = import.meta.env.VITE_BRAND || 'venxr';
export const PUBLIC_URL = trimSlash(import.meta.env.VITE_PUBLIC_URL || 'https://mcp.venxr.ai');

/** Shown when the tool services haven't reported their tools yet. */
export const TOOL_COUNT_FALLBACK = 177;

export const DEFAULT_DESCRIPTION =
  'Connect Meta Ads, Google Ads and more ad, analytics and commerce platforms to Claude, ChatGPT, Cursor and any MCP client. Analyse, build and optimise campaigns, with every call logged.';

export const DEFAULT_META: Meta = {
  brand: BRAND,
  publicUrl: PUBLIC_URL,
  mcpUrl: `${PUBLIC_URL}/mcp`,
  supportEmail: 'support@venxr.com',
  paymentProcessor: 'Dodo Payments',
  legalName: BRAND,
  address: '',
  phone: '',
  googleEnabled: true,
  toolCounts: { meta: 0, google: 0, total: TOOL_COUNT_FALLBACK },
  plans: DEFAULT_PLANS,
  billing: { provider: 'dodo', ready: true, oneTime: false },
  authProviders: [],
  // Names only: tool counts and which platforms this server can connect come from /api/v1/meta.
  platforms: (PLATFORMS as Omit<PublicPlatform, 'tools'>[]).map((p) => ({ ...p, tools: 0 })),
};



/** Connectors people can connect now (while not yet known, on the pre-rendered page: every one listed). */
export const availablePlatforms = (m: Meta) => (m.platforms ?? []).filter((p) => p.available !== false);

/** Tools people can use today (Meta, Google Ads when enabled, available connectors), or the fallback while the
 * tool services are starting. */
export function toolTotal(m: Meta): number {
  if (!m.platforms) return m.toolCounts.total || TOOL_COUNT_FALLBACK;
  const core = m.toolCounts.meta + (m.googleEnabled ? m.toolCounts.google : 0);
  return core + availablePlatforms(m).reduce((n, p) => n + p.tools, 0) || TOOL_COUNT_FALLBACK;
}

/** How many platforms the AI can work with today: Meta, Google Ads when enabled, and every available connector. */
export const platformCount = (m: Meta) => (m.googleEnabled ? 2 : 1) + availablePlatforms(m).length;

/** "Meta, Google Ads and 20 more platforms", or "Meta and Google Ads" before the connectors are known. */
export function platformsLabel(m: Meta): string {
  const core = m.googleEnabled ? 'Meta and Google Ads' : 'Meta Ads';
  const more = availablePlatforms(m).length;
  if (!more) return core;
  return `${m.googleEnabled ? 'Meta, Google Ads' : 'Meta Ads'} and ${more} more platforms`;
}

/** Server name used in client configs, e.g. "venxr-ads". */
export const serverKey = (brand: string) => `${brand.toLowerCase()}-ads`;
