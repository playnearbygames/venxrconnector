import type { Interval, Plan, PlanId } from '../lib/plans.ts';

/**
 * Response shapes of /api/v1 (docs/ARCHITECTURE.md). Every field is camelCase and timestamps are ISO-8601
 * strings in UTC. Fields marked "assumed" are not spelled out in the architecture doc; the backend should match.
 */

/** Meta and Google Ads have their own tool services and dashboard cards. */
export type CorePlatform = 'meta' | 'google';
/** Any connected platform: Meta, Google Ads, or a key of a ConnectorPlatform (dv360, linkedin_ads, shopify, …). */
export type Platform = CorePlatform | (string & {});
export type CallStatus = 'success' | 'error' | 'blocked';
export type Iso = string;

// ---------------- Public ----------------

export interface AuthProvider {
  id: string;
  label: string;
}

export interface Meta {
  brand: string;
  publicUrl: string;
  mcpUrl: string;
  supportEmail: string;
  paymentProcessor: string;
  /** Assumed: legal entity, address and phone for the legal/contact pages (empty when not set). */
  legalName: string;
  address: string;
  phone: string;
  googleEnabled: boolean;
  toolCounts: { meta: number; google: number; connectors?: number; total: number };
  /** The platforms beyond Meta and Google Ads, and how many tools each offers. */
  /** Every platform beyond Meta and Google Ads (backend/tools/connectors), with its tool count. */
  platforms?: PublicPlatform[];
  plans: Plan[];
  billing: { provider: 'dodo'; ready: boolean; oneTime: boolean };
  authProviders: AuthProvider[];
}

export interface PublicPlatform {
  key: string;
  name: string;
  kind: PlatformKind;
  kindTitle: string;
  about: string;
  color: string;
  short: string;
  tools: number;
  /** People can connect it now (the server has its app keys); false: coming soon; unset: not known yet (the
   * pre-rendered page, before /api/v1/meta answers). */
  available?: boolean;
}

export interface ToolList {
  meta: string[];
  google: string[];
  /** Every other platform's tool names, by platform key. */
  others?: Record<string, string[]>;
}

export interface DeletionStatus {
  code: string;
  status: string;
}

// ---------------- Auth / account ----------------

export interface User {
  id: string;
  email: string;
  name: string | null;
  avatarUrl: string | null;
  emailVerified: boolean;
  hasPassword: boolean;
  isAdmin: boolean;
  isSuperAdmin: boolean;
  createdAt: Iso;
}

export interface Identity {
  provider: string;
  email: string | null;
  createdAt: Iso;
  lastLoginAt: Iso | null;
}

export interface AccountSettings {
  user: User;
  identities: Identity[];
  providers: AuthProvider[];
  /** Number of browsers the user is signed in on. */
  sessions: number;
}

// ---------------- Dashboard ----------------

export interface AdAccount {
  id: string;
  name: string;
  currency: string | null;
  status: string;
  business: string | null;
}

export interface Connection {
  platform: Platform;
  /** "active" or "needs_reconnect". */
  status: string;
  accountName: string | null;
  accounts: AdAccount[];
  tokenExpiresAt: Iso | null;
  lastError: string | null;
  syncedAt: Iso | null;
}

export interface RecentCall {
  id: string;
  createdAt: Iso;
  toolName: string;
  status: CallStatus;
  durationMs: number | null;
  errorMessage: string | null;
  /** Assumed: lets the overview name the client the same way the activity log does. */
  authKind: 'link' | 'oauth' | null;
  oauthClient: string | null;
  clientUserAgent: string | null;
}

export interface UsageSummary {
  /** Billable calls this month: what the plan's quota (and billing) counts. */
  thisMonth: number;
  /** The same calls per platform (key), most used first. */
  byPlatform: { platform: string; calls: number }[];
  enabledAccounts: number;
  total: number;
  last30: number;
  errors30: number;
  /** 14 entries, oldest first; `day` is YYYY-MM-DD. */
  daily: { day: string; calls: number }[];
  recent: RecentCall[];
}

export interface OAuthApp {
  clientId: string;
  clientName: string | null;
  createdAt: Iso;
  lastUsedAt: Iso | null;
}

/** Assumed: the current subscription status, so the plan card can warn about a failed payment. */
export interface PlanSummary {
  id: PlanId;
  name: string;
  calls: number;
  accounts: number;
  subscriptionStatus?: string | null;
}

export type PlatformKind = 'ads' | 'analytics' | 'attribution' | 'verification' | 'commerce' | 'seo';

/** A platform served by the connectors process (GET /platforms, and `platforms` in GET /dashboard). */
export interface ConnectorPlatform {
  key: string;
  name: string;
  kind: PlatformKind;
  /** One line: what the AI can do with it. */
  about: string;
  /** Brand colour and letter for its badge. */
  color: string;
  short: string;
  /** oauth: its sign-in page (/connect/{key}); token: a pasted API token; shopify: the store's app keys. */
  connect: 'oauth' | 'token' | 'shopify';
  configured: boolean;
  notConfiguredReason: string | null;
  accountWord: string;
  tokenLabel: string;
  setupHint: string;
  tools: number;
  connection: Connection | null;
}

export interface PlatformList {
  platforms: ConnectorPlatform[];
  kindTitles: Record<PlatformKind, string>;
}

export interface PlatformTool {
  /** As the AI sees it, e.g. linkedin_ads_run_report. */
  name: string;
  title: string;
  summary: string;
  description: string;
  readOnly: boolean;
}

/** One platform's page (GET /platforms/{key}). */
export interface PlatformDetail extends ConnectorPlatform {
  kindTitle: string;
  /** The platform's own words for account / campaign / adset / ad. */
  levels: Record<string, string>;
  accounts: AccountRow[];
  /** `accounts` is the plan's limit and `enabled` the count in use, both across every platform. */
  plan: { id: string; name: string; accounts: number; enabled: number; calls: number; callsUsed: number };
  /** Billable calls on this platform this month. */
  callsThisMonth: number;
  /** False while the connectors process is starting or down. */
  toolsAvailable: boolean;
  toolList: PlatformTool[];
  examples: string[];
  message?: string | null;
}

export interface Dashboard {
  serverUrl: string;
  privateLink: string;
  connections: { meta: Connection | null; google: Connection | null };
  platforms: ConnectorPlatform[];
  plan: PlanSummary;
  usage: UsageSummary;
  oauthApps: OAuthApp[];
  tools: ToolList;
  googleEnabled: boolean;
  metaConfigured: boolean;
  googleConfigured: boolean;
}

export interface AccountRow {
  platform: Platform;
  id: string;
  name: string;
  currency: string | null;
  status: string | null;
  business: string | null;
  enabled: boolean;
}

export interface AccountsResponse {
  plan: PlanSummary;
  rows: AccountRow[];
  /** Platform key -> its name, for every platform with a row. */
  labels?: Record<string, string>;
}

// ---------------- Activity ----------------

export interface CallRow {
  id: string;
  createdAt: Iso;
  toolName: string;
  platform: Platform | null;
  status: CallStatus;
  durationMs: number | null;
  accountId: string | null;
  errorMessage: string | null;
  authKind: 'link' | 'oauth' | null;
  oauthClient: string | null;
  clientUserAgent: string | null;
  upstreamCount: number;
  /** Admin lists only. */
  userEmail?: string | null;
  /** Whether the call counts against the plan's quota (refused calls don't). */
  billable: boolean;
}

export interface CallStats {
  total: number;
  errors: number;
  blocked: number;
  last24: number;
  p50: number | null;
  p95: number | null;
  byPlatform?: { platform: string; calls: number }[];
  topTools: { toolName: string; calls: number; errors: number; avgMs: number | null }[];
}

export interface CallList {
  rows: CallRow[];
  total: number;
  page: number;
  pages: number;
  tools: string[];
  retentionDays: number;
  stats: CallStats;
}

export interface UpstreamCall {
  method?: string;
  url?: string;
  params?: unknown;
}

export interface CallDetail extends CallRow {
  arguments: unknown;
  responseBody: unknown;
  responseBytes: number | null;
  upstreamCalls: UpstreamCall[] | null;
  requestId: string | null;
}

export interface CallFilters {
  platform?: string;
  status?: string;
  tool?: string;
  q?: string;
  page?: number;
}

// ---------------- Billing ----------------

export interface Subscription {
  plan: PlanId;
  planName: string;
  /** "dodo" (renewing), "dodo_once" (one-time pass) or "manual" (granted by the team). */
  provider: string;
  status: string;
  interval: Interval;
  currentPeriodStart: Iso | null;
  currentPeriodEnd: Iso | null;
  cancelAtPeriodEnd: boolean;
  /** A one-time pass (provider "dodo_once"): it runs out instead of renewing. */
  oneTime: boolean;
  /** Granted by the team (provider "manual"): nothing to pay or manage. */
  comp: boolean;
}

export interface BillingInfo {
  plan: PlanSummary;
  /** The subscription that grants the current plan, or null. */
  subscription: Subscription | null;
  /** The most recent subscription when it has ended (shown as history), or null. */
  ended: Subscription | null;
  /** Billable calls this month (refused calls don't count). */
  used: number;
  ready: boolean;
  oneTime: boolean;
}

export interface SyncResult {
  subscription: Subscription | null;
  message: string;
}

/** Billing actions answer with a URL to open, or (assumed) a message when there is nothing to open. */
export interface RedirectResponse {
  url?: string | null;
  message?: string | null;
}

// ---------------- MCP OAuth consent ----------------

export interface ConsentRequest {
  clientName: string;
  redirectHost: string;
  email: string;
}

// ---------------- Admin ----------------
// Mirrors backend/app/schemas/admin.py (camelCase on the wire; note `p95_7` arrives as `p957`).

export interface DailyCalls {
  day: string;
  success: number;
  error: number;
  blocked: number;
  users?: number;
}

export interface ClientBreakdown {
  client: string;
  calls: number;
  oauth: number;
  link?: number;
}

export interface AdminOverview {
  kpis: {
    users: number;
    signups7: number;
    signups30: number;
    dau: number;
    wau: number;
    mau: number;
    connectedUsers: number;
    metaUsers: number;
    googleUsers: number;
    needsReconnect: number;
    expiring7: number;
    oauthUsers: number;
    linkUsers: number;
    callsToday: number;
    calls7: number;
    calls30: number;
    errors30: number;
    blocked30: number;
    /** p95 duration over 7 days (backend field p95_7). */
    p957: number | null;
  };
  mrr: number;
  paying: number;
  comped: number;
  pastDue: number;
  planCounts: Partial<Record<string, number>>;
  series: DailyCalls[];
  signups: { day: string; n: number }[];
  topUsers: { id: string; email: string; calls: number; errors: number; lastCall: Iso | null }[];
  topTools: { toolName: string; calls: number; errors: number; p95: number | null }[];
  clients: ClientBreakdown[];
  errors: { id: string; email: string | null; toolName: string; errorMessage: string | null; createdAt: Iso }[];
  nearLimit: { id: string; email: string; plan: string; used: number; limit: number; pct: number }[];
}

export interface AdminUserRow {
  id: string;
  email: string;
  createdAt: Iso;
  isAdmin: boolean;
  isSuper: boolean;
  suspendedAt: Iso | null;
  plan: string;
  subStatus: string | null;
  billingInterval: string | null;
  subProvider: string | null;
  subEnd: Iso | null;
  comp: boolean;
  conns: { platform: Platform; status: string; name: string | null; accounts: number }[];
  callsMonth: number;
  callsTotal: number;
  errors30: number;
  lastCall: Iso | null;
  oauthApps: number;
  linkLastUsed: Iso | null;
  limit: number;
  pct: number;
}

/** Filtered rows, how many matched, and counts over all users for the KPI tiles. */
export interface AdminUsers {
  rows: AdminUserRow[];
  matched: number;
  summary: { total: number; paying: number; connected: number; active30: number; reconnect: number };
}

export interface AdminSub {
  id: string;
  provider: string;
  plan: string;
  billingInterval: string;
  status: string;
  currentPeriodStart: Iso | null;
  currentPeriodEnd: Iso | null;
  cancelAtPeriodEnd: boolean;
  providerSubscriptionId: string;
  providerCustomerId: string | null;
  reason: string | null;
  grantedBy: string | null;
  createdAt: Iso;
  updatedAt: Iso;
}

export interface AdminUserConnection {
  id: string;
  platform: Platform;
  externalAccountId: string | null;
  externalAccountName: string | null;
  status: string;
  lastError: string | null;
  scopes: string | null;
  tokenExpiresAt: Iso | null;
  createdAt: Iso;
  updatedAt: Iso;
  /** How many ad accounts the connection shares (the list itself is not sent). */
  accounts: number;
  syncedAt: string | null;
}

export interface AdminAuditEntry {
  adminEmail: string;
  targetEmail?: string | null;
  targetUserId?: string | null;
  action: AdminAction;
  /** Stored as written by the action (snake_case keys: plan, months, reason, platform, client_name, …). */
  details: Record<string, unknown> | null;
  createdAt: Iso;
}

export interface AdminBillingEvent {
  provider?: string | null;
  eventType: string;
  eventId?: string | null;
  receivedAt: Iso;
  processed: boolean;
  error: string | null;
  email?: string | null;
}

export interface AdminUserDetail {
  user: {
    id: string;
    email: string;
    name: string | null;
    createdAt: Iso;
    isAdmin: boolean;
    isSuper: boolean;
    suspendedAt: Iso | null;
    suspendedReason: string | null;
    emailVerifiedAt: Iso | null;
  };
  /** Plan id. */
  plan: string;
  comp: AdminSub | null;
  subs: AdminSub[];
  connections: AdminUserConnection[];
  links: { id: string; createdAt: Iso; lastUsedAt: Iso | null; revokedAt: Iso | null }[];
  apps: { clientId: string; clientName: string | null; firstAt: Iso; lastUsedAt: Iso | null; active: boolean }[];
  daily: DailyCalls[];
  tools: { toolName: string; calls: number; errors: number }[];
  clients: ClientBreakdown[];
  accounts: { accountId: string; platform: Platform | null; calls: number; lastCall: Iso }[];
  recent: { id: string; toolName: string; status: CallStatus; durationMs: number | null; createdAt: Iso; errorMessage: string | null }[];
  events: AdminBillingEvent[];
  totals: { total: number; month: number; errors30: number };
  audit: AdminAuditEntry[];
  /** Whether the signed-in admin is a super admin (ADMIN_EMAILS). */
  viewerIsSuper: boolean;
}

export interface AdminConnectionRow {
  id: string;
  userId: string;
  email: string;
  platform: Platform;
  externalAccountName: string | null;
  status: string;
  lastError: string | null;
  tokenExpiresAt: Iso | null;
  createdAt: Iso;
  updatedAt: Iso;
  accounts: number;
  enabled: number | null;
}

export interface AdminPlatformConnSummary {
  total: number;
  needsReconnect: number;
}

/** Filtered rows plus counts over all connections: one entry per platform the backend summarises, and expiring7. */
export interface AdminConnections {
  rows: AdminConnectionRow[];
  summary: { expiring7: number } & Record<string, AdminPlatformConnSummary | number>;
}

export interface AdminUsage {
  days: number;
  tools: {
    toolName: string;
    platform: Platform | null;
    calls: number;
    users: number;
    errors: number;
    blocked: number;
    avgMs: number | null;
    p95: number | null;
  }[];
  platforms: { platform: string; calls: number; users: number; errors: number }[];
  hours: { hour: number; calls: number }[];
  clients: ClientBreakdown[];
  statuses: { status: string; calls: number }[];
}

export interface AdminBilling {
  mrr: number;
  live: number;
  comped: number;
  churn: { new30: number; canceled30: number };
  byPlan: { plan: string; subs: number; mrr: number }[];
  events: AdminBillingEvent[];
  subs: {
    email: string;
    userId: string;
    plan: string;
    billingInterval: string;
    status: string;
    provider: string;
    currentPeriodEnd: Iso | null;
    cancelAtPeriodEnd: boolean;
    providerSubscriptionId: string;
    providerCustomerId: string | null;
    createdAt: Iso;
    updatedAt: Iso;
  }[];
}

export interface AdminApp {
  clientId: string;
  clientName: string | null;
  redirect: string | null;
  users: number;
  activeTokens: number;
  calls30: number;
  lastUsed: Iso | null;
  createdAt: Iso;
}

/** GET /admin/apps answers with a plain list. */
export type AdminApps = AdminApp[];

export interface AdminSystem {
  checks: { name: string; ok: boolean; detail: string }[];
  db: { size: string; now: Iso };
  tables: { table: string; rows: number }[];
  migrations: { name: string; appliedAt: Iso }[];
  audit: AdminAuditEntry[];
}

export type AdminAction =
  | 'comp_plan'
  | 'remove_comp'
  | 'suspend'
  | 'unsuspend'
  | 'sign_out'
  | 'revoke_ai_access'
  | 'revoke_app'
  | 'disconnect_platform'
  | 'make_admin'
  | 'remove_admin'
  | 'delete_user';

export type AdminActionInput = { action: AdminAction } & Record<string, string>;
