import express, { type NextFunction, type Request, type Response } from 'express';
import { rateLimit } from 'express-rate-limit';
import { createHmac, randomBytes } from 'node:crypto';
import { config, googleConfigured, googleToolkitEnabled, metaConfigured, metaToolkitEnabled } from '../config.js';
import { decrypt, hashPassword, safeEqual, verifyPassword } from '../crypto.js';
import { query } from '../db.js';
import { ProviderError } from '../providers/common.js';
import { metaListAdAccounts } from '../providers/meta.js';
import { googleListAccounts } from '../providers/google.js';
import { googleAccessToken } from '../connections.js';
import { upstreamTools } from '../mcp/metaUpstream.js';
import {
  type User,
  createSession,
  createUser,
  deleteConnection,
  deleteMetaConnectionsByExternalId,
  deleteSession,
  deleteUser,
  findSessionUser,
  findUserByEmail,
  getConnection,
  getOrCreateMcpSecret,
  isAdmin,
  isSuperAdmin,
  listConnections,
  markNeedsReconnect,
  mcpUrlFor,
  regenerateMcpSecret,
  updateConnectionMetadata,
  usageForUser,
} from '../repo.js';
import { activeSubscription, changePlan, customerPortalUrl, handlePaddleEvent, latestSubscription, planFor, verifyPaddleSignature } from '../billing.js';
import { type Interval, type PlanId, PAID_PLANS, PLANS, billingConfigured, priceIdFor } from '../plans.js';
import { accountsFor, callStats, callsThisMonth, getCall, listCalls, retentionFor, saveEnabledAccounts, toolNamesUsed } from '../usage.js';
import { completeAuthorization, listOAuthApps, loadPendingAuthorization, revokeOAuthApp } from '../oauthServer.js';
import { authPage, dashboardPage, esc, fmtDate, layout, type AppSection, type SiteSection } from '../views.js';
import { adminApps, adminBilling, adminConnections, adminOverview, adminSystem, adminUsage as adminUsageStats, adminUserDetail, adminUsers } from '../admin.js';
import { type AdminTab, type UserFilters, adminAppsPage, adminBillingPage, adminConnectionsPage, adminOverviewPage, adminShell, adminSystemPage, adminUsagePage, adminUserPage, adminUsersPage } from '../adminPages.js';
import { isPalette } from '../theme.js';
import { RevenueCatError, handleRevenueCatEvent, managementUrl, purchaseLink, syncCustomer, verifyRevenueCatWebhook } from '../revenuecat.js';
import { createDodoCheckout, dodoChangePlan, dodoOneTime, dodoPortalUrl, handleDodoEvent, verifyDodoWebhook } from '../dodo.js';
import { ACTION_LABEL, ActionError, type AdminAction, actionsForUser, recentAdminActions, runAdminAction } from '../adminActions.js';
import {
  consentPage,
  dataDeletionPage,
  docsPage,
  homePage,
  paddleHead,
  pricingPage,
  contactPage,
  privacyPage,
  refundsPage,
  securityPage,
  termsPage,
} from '../pages.js';
import { accountsPage, activityPage, appsCard, billingPage, callDetailPage, planUsageCard } from '../appPages.js';

const SESSION_COOKIE = 'sid';

// ---------- session middleware ----------
export async function loadUser(req: Request, res: Response, next: NextFunction) {
  const raw = req.cookies?.[SESSION_COOKIE];
  res.locals.user = raw ? await findSessionUser(raw) : null;
  next();
}

export function requireUser(req: Request, res: Response, next: NextFunction) {
  if (!res.locals.user) return res.redirect('/login?next=' + encodeURIComponent(req.originalUrl));
  next();
}

const currentUser = (res: Response) => res.locals.user as User;

/** Only same-site relative paths, so `next` can't be used for an open redirect. */
const safeNext = (v: unknown) => (typeof v === 'string' && /^\/(?!\/)[^\s\\]*$/.test(v) ? v : '/dashboard');

function render(
  res: Response,
  req: Request,
  title: string,
  body: string,
  active?: AppSection | SiteSection,
  extra: { site?: boolean; head?: string; description?: string } = {},
) {
  const user = (res.locals.user as User | null) ?? null;
  res.type('html').send(
    layout(title, body, {
      user,
      active,
      admin: user ? isAdmin(user) : false,
      flash: {
        msg: (res.locals.flashMsg as string | undefined) ?? (typeof req.query.msg === 'string' ? req.query.msg : undefined),
        err: typeof req.query.err === 'string' ? req.query.err : undefined,
      },
      // ?palette=ocean previews another colour palette (development only; production uses PALETTE from .env).
      palette: !config.isProd && isPalette(req.query.palette) ? req.query.palette : undefined,
      ...extra,
    }),
  );
}

async function startSession(res: Response, userId: string) {
  const raw = await createSession(userId);
  res.cookie(SESSION_COOKIE, raw, {
    httpOnly: true,
    sameSite: 'lax', // blocks cross-site form POSTs (CSRF) while allowing OAuth redirects back
    secure: config.isProd,
    maxAge: 30 * 24 * 3600 * 1000,
  });
}

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const BRAND = config.company.name;

async function toolNames() {
  const [meta, google] = await Promise.all([
    metaToolkitEnabled() ? upstreamTools('meta') : null,
    config.enableGoogle && googleToolkitEnabled() ? upstreamTools('google') : null,
  ]);
  return { meta: meta?.tools.map((t) => t.name) ?? [], google: google?.tools.map((t) => t.name) ?? [] };
}

/** The tool count shown everywhere: what the AI actually gets, or a floor when the helpers are still starting. */
const toolCount = (t: { meta: string[]; google: string[] }) => t.meta.length + (config.enableGoogle ? t.google.length : 0) || 170;

export function webRouter() {
  const r = express.Router();
  const form = express.urlencoded({ extended: false });
  const authLimiter = rateLimit({ windowMs: 15 * 60_000, limit: 20, standardHeaders: 'draft-8', legacyHeaders: false, message: 'Too many attempts. Try again in 15 minutes.' });

  // ================= Public site =================
  r.get('/', async (req, res) => {
    const tools = await toolNames();
    render(res, req, `${BRAND}: run Meta and Google Ads from Claude and ChatGPT`, homePage({ metaTools: tools.meta.length, googleTools: tools.google.length, google: config.enableGoogle }), 'product', {
      site: true,
      description: `Connect Meta Ads${config.enableGoogle ? ' and Google Ads' : ''} to Claude, ChatGPT, Cursor and any MCP client. ${toolCount(tools)} tools to analyse, build and optimise campaigns, with every call logged.`,
    });
  });
  r.get('/health', (_req, res) => res.json({ ok: true }));

  r.get('/pricing', async (req, res) => {
    const user = (res.locals.user as User | null) ?? null;
    const sub = user ? await activeSubscription(user.id) : null;
    const prices: Record<string, string> = {};
    for (const p of PAID_PLANS) for (const iv of ['month', 'year'] as Interval[]) prices[`${p}_${iv}`] = priceIdFor(p, iv);
    const plan = typeof req.query.plan === 'string' && PAID_PLANS.includes(req.query.plan as PlanId) ? req.query.plan : undefined;
    render(
      res,
      req,
      `Pricing · ${BRAND}`,
      pricingPage({
        user: user ? { id: user.id, email: user.email } : null,
        currentPlan: user ? ((sub?.plan as PlanId) ?? 'free') : null,
        billingReady: billingConfigured(),
        paddle: { env: config.paddle.env, clientToken: config.paddle.clientToken },
        provider: config.billingProvider,
        prices,
        preselect: plan,
      }),
      'pricing',
      { site: true, head: billingConfigured() && config.billingProvider === 'paddle' ? paddleHead() : '', description: `${BRAND} plans: Free, Starter $29, Pro $79, Agency $199 per month.` },
    );
  });

  r.get('/docs', async (req, res) => {
    const tools = await toolNames();
    render(res, req, `Setup guides · ${BRAND}`, docsPage({ metaTools: tools.meta, googleTools: tools.google, google: config.enableGoogle }), 'docs', { site: true });
  });
  r.get('/security', (req, res) => render(res, req, `Security · ${BRAND}`, securityPage(), 'security', { site: true }));
  r.get('/privacy', (req, res) => render(res, req, `Privacy policy · ${BRAND}`, privacyPage(), undefined, { site: true }));
  r.get('/terms', (req, res) => render(res, req, `Terms of service · ${BRAND}`, termsPage(), undefined, { site: true }));
  r.get('/refunds', (req, res) => render(res, req, `Cancellation & refund policy · ${BRAND}`, refundsPage(), undefined, { site: true }));
  r.get('/contact', (req, res) => render(res, req, `Contact · ${BRAND}`, contactPage(), undefined, { site: true }));
  r.get('/data-deletion', async (req, res) => {
    const code = typeof req.query.code === 'string' ? req.query.code : undefined;
    const found = code ? (await query('select status from deletion_requests where confirmation_code = $1', [code]))[0] : null;
    render(res, req, `Data deletion · ${BRAND}`, dataDeletionPage(code, found?.status), undefined, { site: true });
  });

  // ================= Auth =================
  r.get('/signup', (req, res) => render(res, req, 'Sign up', authPage('signup', '', safeNext(req.query.next))));
  r.post('/signup', authLimiter, form, async (req, res) => {
    const next = safeNext(req.body.next);
    const back = (err: string) => res.redirect(`/signup?next=${encodeURIComponent(next)}&err=${encodeURIComponent(err)}`);
    const email = String(req.body.email ?? '').trim().toLowerCase();
    const password = String(req.body.password ?? '');
    if (!EMAIL_RE.test(email)) return back('Please enter a valid email');
    if (password.length < 8) return back('Password must be at least 8 characters');
    if (req.body.terms !== 'on') return back('Please accept the terms of service and privacy policy');
    if (await findUserByEmail(email)) return res.redirect(`/login?next=${encodeURIComponent(next)}&err=${encodeURIComponent('Account already exists, please log in')}`);
    const user = await createUser(email, await hashPassword(password));
    await startSession(res, user!.id);
    res.redirect(next);
  });

  r.get('/login', (req, res) => render(res, req, 'Log in', authPage('login', '', safeNext(req.query.next))));
  r.post('/login', authLimiter, form, async (req, res) => {
    const next = safeNext(req.body.next);
    const email = String(req.body.email ?? '').trim().toLowerCase();
    const user = await findUserByEmail(email);
    if (!user || !(await verifyPassword(String(req.body.password ?? ''), user.password_hash)))
      return res.redirect(`/login?next=${encodeURIComponent(next)}&err=${encodeURIComponent('Wrong email or password')}`);
    if (user.suspended_at)
      return res.redirect(`/login?err=${encodeURIComponent(`This account is suspended. Contact ${config.company.supportEmail} for help.`)}`);
    await startSession(res, user.id);
    res.redirect(next);
  });

  r.post('/logout', form, async (req, res) => {
    const raw = req.cookies?.[SESSION_COOKIE];
    if (raw) await deleteSession(raw);
    res.clearCookie(SESSION_COOKIE);
    const next = typeof req.body?.next === 'string' ? safeNext(req.body.next) : null;
    res.redirect(next ? `/login?next=${encodeURIComponent(next)}` : '/');
  });

  // ================= MCP OAuth consent =================
  r.get('/oauth/consent', async (req, res) => {
    const pending = await loadPendingAuthorization(String(req.query.req ?? ''));
    if (!pending) return render(res, req, 'Link expired', `<div class="auth-wrap"><div class="card auth-card"><h1>This request expired</h1><p class="muted">Go back to your AI app and click Connect again.</p></div></div>`);
    if (!res.locals.user) return res.redirect('/login?next=' + encodeURIComponent(req.originalUrl));
    render(res, req, `Connect ${pending.clientName}`, consentPage({ clientName: pending.clientName, reqId: pending.id, email: currentUser(res).email, redirectHost: new URL(pending.redirectUri).host }));
  });
  r.post('/oauth/consent', form, requireUser, async (req, res) => {
    const pending = await loadPendingAuthorization(String(req.body.req ?? ''));
    if (!pending) return res.redirect('/dashboard?err=' + encodeURIComponent('That connection request expired. Click Connect in your AI app again.'));
    res.redirect(await completeAuthorization(pending, currentUser(res), req.body.decision === 'approve'));
  });
  r.post('/oauth-apps/revoke', form, requireUser, async (req, res) => {
    await revokeOAuthApp(currentUser(res).id, String(req.body.client_id ?? ''));
    res.redirect('/dashboard?msg=' + encodeURIComponent('App access revoked.'));
  });

  // ================= Dashboard =================
  r.get('/dashboard', requireUser, async (req, res) => {
    const user = currentUser(res);
    const [secret, meta, google, usage, tools, { plan, subscription }, used, apps] = await Promise.all([
      getOrCreateMcpSecret(user.id),
      getConnection(user.id, 'meta'),
      config.enableGoogle ? getConnection(user.id, 'google') : null,
      usageForUser(user.id),
      toolNames(),
      planFor(user.id),
      callsThisMonth(user.id),
      listOAuthApps(user.id),
    ]);
    const accounts = await accountsFor(user.id, plan);
    render(
      res,
      req,
      `Overview · ${BRAND}`,
      dashboardPage({
        user,
        mcpUrl: mcpUrlFor(secret),
        usage,
        meta: meta ?? undefined,
        metaConfigured: metaConfigured(),
        googleEnabled: config.enableGoogle,
        google: google ?? undefined,
        googleConfigured: googleConfigured(),
        metaTools: tools.meta.length ? tools.meta : null,
        googleTools: tools.google.length ? tools.google : null,
        planCard: planUsageCard(plan, used, accounts.filter((a) => a.enabled).length, subscription),
        appsCard: appsCard(apps),
      }),
      'dashboard',
    );
  });

  r.post('/mcp-link/regenerate', requireUser, async (_req, res) => {
    await regenerateMcpSecret(currentUser(res).id);
    res.redirect('/dashboard?msg=' + encodeURIComponent('New private link created. Update it wherever you pasted the old one.'));
  });

  r.post('/:platform/refresh-accounts', requireUser, async (req, res) => {
    const platform = req.params.platform;
    if (platform !== 'meta' && !(platform === 'google' && config.enableGoogle)) return res.sendStatus(404);
    const conn = await getConnection(currentUser(res).id, platform);
    if (!conn) return res.redirect('/dashboard');
    try {
      const adAccounts =
        platform === 'meta' ? await metaListAdAccounts(decrypt(conn.access_token_enc)) : await googleListAccounts(await googleAccessToken(conn));
      await updateConnectionMetadata(conn.id, { ...conn.metadata, ad_accounts: adAccounts, accounts_synced_at: new Date().toISOString() });
      res.redirect('/dashboard?msg=' + encodeURIComponent(`Ad accounts refreshed: ${adAccounts.length} found`));
    } catch (err) {
      if (err instanceof ProviderError && err.reconnect) await markNeedsReconnect(conn.id, err.message);
      res.redirect('/dashboard?err=' + encodeURIComponent((err as Error).message));
    }
  });

  r.post('/disconnect/:platform', requireUser, async (req, res) => {
    const platform = req.params.platform;
    if (platform !== 'meta' && platform !== 'google') return res.sendStatus(404);
    await deleteConnection(currentUser(res).id, platform);
    res.redirect('/dashboard?msg=' + encodeURIComponent(`${platform === 'meta' ? 'Meta' : 'Google'} Ads disconnected`));
  });

  // ---------- Accounts ----------
  r.get('/dashboard/accounts', requireUser, async (req, res) => {
    const user = currentUser(res);
    const [{ plan }, conns] = await Promise.all([planFor(user.id), listConnections(user.id)]);
    const rows = await accountsFor(user.id, plan, conns);
    render(
      res,
      req,
      `Accounts · ${BRAND}`,
      accountsPage({ plan, rows, metaConnected: conns.some((c) => c.platform === 'meta'), googleConnected: conns.some((c) => c.platform === 'google'), googleEnabled: config.enableGoogle }),
      'accounts',
    );
  });
  r.post('/dashboard/accounts', form, requireUser, async (req, res) => {
    const user = currentUser(res);
    const { plan } = await planFor(user.id);
    const raw = req.body.enabled;
    const chosen = (Array.isArray(raw) ? raw : raw ? [raw] : []).map(String);
    if (chosen.length > plan.accounts)
      return res.redirect('/dashboard/accounts?err=' + encodeURIComponent(`The ${plan.name} plan allows ${plan.accounts} ad account${plan.accounts === 1 ? '' : 's'}. Upgrade for more.`));
    await saveEnabledAccounts(user.id, chosen);
    res.redirect('/dashboard/accounts?msg=' + encodeURIComponent(`Saved: ${chosen.length} ad account${chosen.length === 1 ? '' : 's'} enabled`));
  });

  // ---------- Activity / call log ----------
  const filtersFrom = (q: Request['query']) => ({
    platform: ['meta', 'google'].includes(String(q.platform)) ? String(q.platform) : undefined,
    status: ['success', 'error', 'blocked'].includes(String(q.status)) ? String(q.status) : undefined,
    tool: typeof q.tool === 'string' && q.tool ? q.tool.slice(0, 120) : undefined,
    q: typeof q.q === 'string' && q.q.trim() ? q.q.trim().slice(0, 120) : undefined,
    page: Number(q.page) > 0 ? Math.floor(Number(q.page)) : 1,
  });

  r.get('/dashboard/activity', requireUser, async (req, res) => {
    const user = currentUser(res);
    const { plan } = await planFor(user.id);
    const days = retentionFor(plan.id);
    const filters = filtersFrom(req.query);
    const [list, stats, tools] = await Promise.all([listCalls(user.id, filters, days), callStats(user.id, days), toolNamesUsed(user.id)]);
    render(res, req, `Activity · ${BRAND}`, activityPage({ base: '/dashboard/activity', ...list, filters, tools, retentionDays: days, stats }), 'activity');
  });
  r.get('/dashboard/activity/:id', requireUser, async (req, res) => {
    if (!/^\d+$/.test(String(req.params.id))) return res.sendStatus(404);
    const call = await getCall(String(req.params.id), currentUser(res).id);
    if (!call) return res.redirect('/dashboard/activity?err=' + encodeURIComponent('Call not found'));
    render(res, req, `${call.tool_name} · Activity`, callDetailPage(call, '/dashboard/activity'), 'activity');
  });

  // ---------- Billing ----------
  r.get('/dashboard/billing', requireUser, async (req, res) => {
    const user = currentUser(res);
    // Back from RevenueCat checkout: sync now instead of waiting for the webhook.
    if (req.query.checkout === 'success' && config.billingProvider === 'revenuecat' && billingConfigured())
      await syncCustomer(user.id).catch((err) => console.warn('[revenuecat] sync after checkout failed', (err as Error).message));
    const [{ plan }, sub, used] = await Promise.all([planFor(user.id), latestSubscription(user.id), callsThisMonth(user.id)]);
    if (req.query.checkout === 'success')
      // Express 5 rebuilds req.query on every read, so the message travels in res.locals.
      res.locals.flashMsg = sub && sub.status !== 'canceled'
        ? `You're on ${PLANS[sub.plan]?.name ?? sub.plan}. Thanks!`
        : 'Payment received. Your plan updates as soon as the payment is confirmed (usually a few seconds); refresh this page.';
    render(res, req, `Billing · ${BRAND}`, billingPage({ plan, sub, used, billingReady: billingConfigured(), email: user.email }), 'billing');
  });

  r.get('/billing/checkout', requireUser, async (req, res) => {
    const user = currentUser(res);
    const plan = String(req.query.plan) as PlanId;
    const interval = (req.query.interval === 'year' ? 'year' : 'month') as Interval;
    if (config.billingProvider === 'paddle' || !billingConfigured()) return res.redirect('/pricing?err=' + encodeURIComponent('Checkout is not configured yet.'));
    if (!PAID_PLANS.includes(plan)) return res.redirect('/pricing');
    // Already paying: plan changes go through /billing/change or the billing portal, never a second subscription.
    const current = await activeSubscription(user.id);
    if (current && (current.provider === 'revenuecat' || (current.provider === 'dodo' && !dodoOneTime())))
      return res.redirect(`/dashboard/billing?err=${encodeURIComponent('You already have a subscription. Use "Change plan" or "Manage billing" instead.')}`);
    try {
      if (config.billingProvider === 'dodo') return res.redirect(await createDodoCheckout(user, plan, interval));
      res.redirect(purchaseLink(user.id, user.email, plan, interval));
    } catch (err) {
      res.redirect('/pricing?err=' + encodeURIComponent((err as Error).message));
    }
  });

  r.post('/billing/portal', requireUser, async (_req, res) => {
    const user = currentUser(res);
    const sub = await latestSubscription(user.id);
    if (!sub) return res.redirect('/pricing');
    try {
      if (sub.provider === 'revenuecat') {
        const url = await managementUrl(user.id);
        if (!url) return res.redirect('/dashboard/billing?err=' + encodeURIComponent('No billing portal is available for this subscription yet. Contact support.'));
        return res.redirect(url);
      }
      if (sub.provider === 'manual') return res.redirect('/dashboard/billing?msg=' + encodeURIComponent('Your plan was granted by the venxr team, so there is nothing to manage or pay.'));
      if (sub.provider === 'dodo' || sub.provider === 'dodo_once') return res.redirect(await dodoPortalUrl(sub));
      res.redirect(await customerPortalUrl(sub));
    } catch (err) {
      res.redirect('/dashboard/billing?err=' + encodeURIComponent((err as Error).message));
    }
  });

  r.post('/billing/change', form, requireUser, async (req, res) => {
    const plan = String(req.body.plan) as PlanId;
    const interval = (req.body.interval === 'year' ? 'year' : 'month') as Interval;
    const sub = await activeSubscription(currentUser(res).id);
    if (sub?.provider === 'revenuecat') {
      const url = await managementUrl(currentUser(res).id).catch(() => null);
      return res.redirect(url ?? '/dashboard/billing?err=' + encodeURIComponent('Use "Manage billing" to change your plan.'));
    }
    if (sub?.provider === 'manual' || sub?.provider === 'dodo_once' || (config.billingProvider === 'dodo' && dodoOneTime()))
      return res.redirect(`/billing/checkout?plan=${encodeURIComponent(plan)}&interval=${interval}`);
    if (sub?.provider === 'dodo') {
      if (!PAID_PLANS.includes(plan)) return res.redirect('/pricing?err=' + encodeURIComponent('Pick a paid plan to switch to.'));
      try {
        await dodoChangePlan(sub, plan, interval);
        return res.redirect('/dashboard/billing?msg=' + encodeURIComponent(`Switched to ${PLANS[plan].name}. The change is prorated.`));
      } catch (err) {
        return res.redirect('/dashboard/billing?err=' + encodeURIComponent((err as Error).message));
      }
    }
    const priceId = PAID_PLANS.includes(plan) ? priceIdFor(plan, interval) : '';
    if (!sub || !priceId) return res.redirect('/pricing?err=' + encodeURIComponent('Pick a paid plan to switch to.'));
    try {
      await changePlan(sub, priceId);
      res.redirect('/dashboard/billing?msg=' + encodeURIComponent(`Switching to ${PLANS[plan].name}. The change is prorated and shows here within a few seconds.`));
    } catch (err) {
      res.redirect('/dashboard/billing?err=' + encodeURIComponent((err as Error).message));
    }
  });

  r.post('/account/delete', requireUser, async (_req, res) => {
    const user = currentUser(res);
    const sub = await activeSubscription(user.id);
    if (sub && !sub.cancel_at_period_end)
      return res.redirect('/dashboard/billing?err=' + encodeURIComponent('Cancel your subscription in "Manage billing" first, then delete your account.'));
    await deleteUser(user.id);
    res.clearCookie(SESSION_COOKIE);
    res.redirect('/?msg=' + encodeURIComponent('Your account and all its data were deleted.'));
  });

  // ================= Admin =================
  // Every /admin page is hidden (404) from non-admins. Admins are ADMIN_EMAILS or users.is_admin.
  const requireAdmin = (req: Request, res: Response, next: NextFunction) => {
    if (!res.locals.user) return res.redirect('/login?next=' + encodeURIComponent(req.originalUrl));
    if (!isAdmin(currentUser(res))) return res.sendStatus(404);
    next();
  };
  const admin = (req: Request, res: Response, tab: AdminTab, title: string, sub: string, body: string, right = '') =>
    render(res, req, tab === 'overview' ? `Admin · ${BRAND}` : `${title} · Admin`, adminShell(tab, title, sub, body, right), 'admin');
  const str = (v: unknown) => (typeof v === 'string' && v.trim() ? v.trim().slice(0, 120) : undefined);

  r.get('/admin', requireAdmin, async (req, res) => {
    admin(req, res, 'overview', 'Admin', 'Everything happening in venxr: users, revenue, connections and tool calls.', adminOverviewPage(await adminOverview()));
  });

  r.get('/admin/users', requireAdmin, async (req, res) => {
    const f: UserFilters = { q: str(req.query.q), plan: str(req.query.plan), platform: str(req.query.platform), state: str(req.query.state), sort: str(req.query.sort) };
    const all = await adminUsers();
    const monthAgo = Date.now() - 30 * 864e5;
    let rows = all.filter((u) => {
      if (f.q && !u.email.includes(f.q.toLowerCase())) return false;
      if (f.plan && u.plan !== f.plan) return false;
      if (f.platform === 'none' && u.conns.length) return false;
      if (f.platform && f.platform !== 'none' && !u.conns.some((c) => c.platform === f.platform)) return false;
      if (f.state === 'active' && !(u.last_call && new Date(u.last_call).getTime() > monthAgo)) return false;
      if (f.state === 'inactive' && u.last_call && new Date(u.last_call).getTime() > monthAgo) return false;
      if (f.state === 'near' && u.pct < 80) return false;
      if (f.state === 'reconnect' && !u.conns.some((c) => c.status !== 'active')) return false;
      if (f.state === 'suspended' && !u.suspended_at) return false;
      if (f.state === 'comp' && !u.comp) return false;
      return true;
    });
    const time = (d: Date | null) => (d ? new Date(d).getTime() : 0);
    if (f.sort === 'calls') rows = rows.sort((a, b) => b.calls_month - a.calls_month);
    else if (f.sort === 'total') rows = rows.sort((a, b) => b.calls_total - a.calls_total);
    else if (f.sort === 'last') rows = rows.sort((a, b) => time(b.last_call) - time(a.last_call));
    admin(req, res, 'users', 'Users', 'Who signed up, what they connected, and how much they use.', adminUsersPage(rows.slice(0, 500), all, f));
  });

  r.get('/admin/users/:id', requireAdmin, async (req, res) => {
    const id = String(req.params.id);
    if (!/^[0-9a-f-]{36}$/i.test(id)) return res.sendStatus(404);
    const d = await adminUserDetail(id);
    if (!d) return res.redirect('/admin/users?err=' + encodeURIComponent('User not found'));
    const viewer = currentUser(res);
    admin(req, res, 'users', esc(d.user.email), `User since ${fmtDate(d.user.created_at)}`,
      adminUserPage(d, await actionsForUser(id), { id: viewer.id, isSuper: isSuperAdmin(viewer) }, isSuperAdmin(d.user)));
  });

  // Every admin action goes through runAdminAction, which checks permissions and writes the audit log.
  r.post('/admin/users/:id/actions', form, requireAdmin, async (req, res) => {
    const id = String(req.params.id);
    if (!/^[0-9a-f-]{36}$/i.test(id)) return res.sendStatus(404);
    const action = String(req.body.action ?? '') as AdminAction;
    if (!(action in ACTION_LABEL)) return res.sendStatus(400);
    const input = Object.fromEntries(Object.entries(req.body as Record<string, unknown>).map(([k, v]) => [k, String(v ?? '')]));
    try {
      const msg = await runAdminAction(currentUser(res), id, action, input);
      res.redirect(action === 'delete_user' ? `/admin/users?msg=${encodeURIComponent(msg)}` : `/admin/users/${id}?msg=${encodeURIComponent(msg)}`);
    } catch (err) {
      if (!(err instanceof ActionError)) console.error('[admin] action failed', err);
      res.redirect(`/admin/users/${id}?err=${encodeURIComponent(err instanceof ActionError ? err.message : 'That action failed. Check the server log.')}`);
    }
  });

  r.get('/admin/connections', requireAdmin, async (req, res) => {
    const f = { platform: str(req.query.platform), status: str(req.query.status) };
    admin(req, res, 'connections', 'Connections', 'Which user is connected to which ad platform, and which connections need attention.', adminConnectionsPage(await adminConnections(), f));
  });

  r.get('/admin/usage', requireAdmin, async (req, res) => {
    const days = [7, 30, 90].includes(Number(req.query.days)) ? Number(req.query.days) : 30;
    admin(req, res, 'usage', 'Usage', 'Tool calls by tool, platform, AI client and hour.', adminUsagePage(await adminUsageStats(days), days));
  });

  r.get('/admin/billing', requireAdmin, async (req, res) => {
    admin(req, res, 'billing', 'Billing', 'Subscriptions, revenue and Paddle webhooks.', adminBillingPage(await adminBilling()));
  });

  r.get('/admin/apps', requireAdmin, async (req, res) => {
    admin(req, res, 'apps', 'AI apps', 'MCP clients that connected through OAuth.', adminAppsPage(await adminApps()));
  });

  r.get('/admin/system', requireAdmin, async (req, res) => {
    const [sys, audit] = await Promise.all([adminSystem(), recentAdminActions()]);
    admin(req, res, 'system', 'System', 'Configuration, tool services, webhooks, database and the admin audit log.', adminSystemPage(sys, audit));
  });

  r.get('/admin/calls', requireAdmin, async (req, res) => {
    const filters = filtersFrom(req.query);
    const [list, stats, tools] = await Promise.all([listCalls(null, filters, 400), callStats(null, 30), toolNamesUsed(null)]);
    admin(req, res, 'calls', 'All tool calls', 'Every MCP tool call across all users. Click a row for the full trace.',
      activityPage({ base: '/admin/calls', admin: true, embedded: true, ...list, filters, tools, retentionDays: 30, stats }));
  });

  r.get('/admin/calls/:id', requireAdmin, async (req, res) => {
    if (!/^\d+$/.test(String(req.params.id))) return res.sendStatus(404);
    const call = await getCall(String(req.params.id), null);
    if (!call) return res.redirect('/admin/calls');
    render(res, req, `${call.tool_name} · Admin`, callDetailPage(call, '/admin/calls', true), 'admin');
  });

  return r;
}

/**
 * Routes that need the raw request body (signature checks). Mounted before any body parser.
 *   POST /webhooks/paddle       Paddle Billing notifications
 *   POST /webhooks/dodo         Dodo Payments notifications (Standard Webhooks)
 *   POST /meta/data-deletion    Meta "Data Deletion Request Callback" (signed_request)
 */
export function webhookRouter() {
  const r = express.Router();

  r.post('/webhooks/paddle', express.raw({ type: '*/*', limit: '1mb' }), async (req, res) => {
    const raw = req.body as Buffer;
    if (!Buffer.isBuffer(raw) || !verifyPaddleSignature(raw, req.get('paddle-signature'))) return res.status(401).json({ error: 'bad signature' });
    try {
      const evt = JSON.parse(raw.toString('utf8'));
      const fresh = await handlePaddleEvent(evt);
      console.log(`[paddle] ${evt.event_type} ${evt.event_id}${fresh ? '' : ' (duplicate)'}`);
      res.json({ ok: true });
    } catch (err) {
      console.error('[paddle] webhook failed', err);
      res.status(500).json({ error: 'processing failed' }); // Paddle retries
    }
  });

  r.post('/webhooks/dodo', express.raw({ type: '*/*', limit: '1mb' }), async (req, res) => {
    const raw = req.body as Buffer;
    const h = { id: req.get('webhook-id'), timestamp: req.get('webhook-timestamp'), signature: req.get('webhook-signature') };
    if (!Buffer.isBuffer(raw) || !verifyDodoWebhook(raw, h)) return res.status(401).json({ error: 'bad signature' });
    try {
      const evt = JSON.parse(raw.toString('utf8'));
      const fresh = await handleDodoEvent(h.id!, evt);
      console.log(`[dodo] ${evt.type} ${h.id}${fresh ? '' : ' (duplicate)'}`);
      res.json({ ok: true });
    } catch (err) {
      console.error('[dodo] webhook failed', err);
      // 4xx for bad payloads (no retry), 5xx for our failures (Dodo retries).
      res.status(err instanceof SyntaxError ? 400 : 500).json({ error: 'processing failed' });
    }
  });

  r.post('/webhooks/revenuecat', express.raw({ type: '*/*', limit: '1mb' }), async (req, res) => {
    const raw = req.body as Buffer;
    if (!Buffer.isBuffer(raw) || !verifyRevenueCatWebhook(raw, req.get('authorization'), req.get('x-revenuecat-webhook-signature')))
      return res.status(401).json({ error: 'unauthorized' });
    try {
      const body = JSON.parse(raw.toString('utf8'));
      const fresh = await handleRevenueCatEvent(body);
      console.log(`[revenuecat] ${body.event?.type} ${body.event?.id}${fresh ? '' : ' (duplicate)'}`);
      res.json({ ok: true });
    } catch (err) {
      console.error('[revenuecat] webhook failed', err);
      // 4xx for bad payloads (no retry), 5xx for our failures (RevenueCat retries).
      res.status(err instanceof RevenueCatError || err instanceof SyntaxError ? 400 : 500).json({ error: 'processing failed' });
    }
  });

  r.post('/meta/data-deletion', express.urlencoded({ extended: false }), async (req, res) => {
    const data = parseSignedRequest(String(req.body?.signed_request ?? ''));
    if (!data?.user_id) return res.status(400).json({ error: 'invalid signed_request' });
    await deleteMetaConnectionsByExternalId(String(data.user_id));
    const code = randomBytes(9).toString('hex');
    await query(`insert into deletion_requests(confirmation_code, platform, external_user_id) values ($1, 'meta', $2)`, [code, String(data.user_id)]);
    res.json({ url: `${config.baseUrl}/data-deletion?code=${code}`, confirmation_code: code });
  });

  return r;
}

/** Meta signed_request: "<base64url sig>.<base64url json>", HMAC-SHA256 with the app secret. */
function parseSignedRequest(signed: string): { user_id?: string } | null {
  const [sig, payload] = signed.split('.');
  if (!sig || !payload || !config.meta.appSecret) return null;
  const expected = createHmac('sha256', config.meta.appSecret).update(payload).digest('base64url');
  if (!safeEqual(expected, sig)) return null;
  try {
    return JSON.parse(Buffer.from(payload, 'base64url').toString('utf8'));
  } catch {
    return null;
  }
}
