import type { Connection, UsageSummary, User } from './repo.js';
import { metaToolkitEnabled } from './config.js';
import { CSS, FONTS_HREF } from './styles.js';
import { ACTIVE_PALETTE, type PaletteName, brandHex, paletteCss } from './theme.js';

/** Full Meta toolkit (company Meta tools service): reads AND writes. Otherwise: one read-only tool. */
const TOOLKIT = metaToolkitEnabled();

// ============================================================================
// Helpers
// ============================================================================
export const esc = (v: unknown) =>
  String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]!);

export const fmtDateTime = (d: Date | string | null | undefined) =>
  d ? new Date(d).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', timeZone: 'UTC' }) + ' UTC' : '—';
export const fmtDate = (d: Date | string | null | undefined) =>
  d ? new Date(d).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' }) : '—';

export function timeAgo(d: Date | string | null | undefined): string {
  if (!d) return 'never';
  const s = Math.round((Date.now() - new Date(d).getTime()) / 1000);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

const ICONS: Record<string, string> = {
  check: '<path d="M20 6 9 17l-5-5"/>',
  copy: '<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
  refresh: '<path d="M21 12a9 9 0 1 1-3-6.7L21 8"/><path d="M21 3v5h-5"/>',
  link: '<path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7"/><path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/>',
  shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
  lock: '<rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>',
  chart: '<path d="M3 3v18h18"/><path d="M7 16v-5M12 16V8M17 16v-8"/>',
  bolt: '<path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"/>',
  plug: '<path d="M9 2v6M15 2v6M6 8h12v4a6 6 0 0 1-12 0V8zM12 18v4"/>',
  chat: '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
  key: '<circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6M15.5 7.5l3 3L22 7l-3-3"/>',
  x: '<path d="M18 6 6 18M6 6l12 12"/>',
  arrow: '<path d="M5 12h14M12 5l7 7-7 7"/>',
  logout: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/>',
  megaphone: '<path d="m3 11 18-5v12L3 14v-3z"/><path d="M11.6 16.8a3 3 0 1 1-5.8-1.6"/>',
  alert: '<circle cx="12" cy="12" r="10"/><path d="M12 8v4M12 16h.01"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>',
  menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
};
export const icon = (name: string, size = 16) =>
  `<svg class="i" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] ?? ''}</svg>`;

export const logoSvg = (fill: string) => `<svg width="28" height="28" viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="9" fill="${fill}"/><path d="M8.5 10.5 16 22l7.5-11.5" fill="none" stroke="#fff" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/><circle cx="23.5" cy="10.5" r="2.6" fill="#ffffff" fill-opacity=".75"/></svg>`;
export const LOGO = logoSvg(brandHex());

// ============================================================================
// Styles
// ============================================================================
// ============================================================================
// Client-side behaviour (copy buttons, tabs, prompt copy, flash dismiss)
// ============================================================================
const JS = `
document.addEventListener('click', async (e) => {
  const copyBtn = e.target.closest('[data-copy]');
  if (copyBtn) {
    const src = copyBtn.getAttribute('data-copy');
    const text = src.startsWith('#') ? document.querySelector(src).value : src;
    try { await navigator.clipboard.writeText(text); } catch {}
    const label = copyBtn.querySelector('.label');
    if (label) { const old = label.innerHTML; label.textContent = 'Copied!'; setTimeout(() => label.innerHTML = old, 1400); }
  }
  const tab = e.target.closest('[role=tab]');
  if (tab) {
    const group = tab.closest('[data-tabs]');
    group.querySelectorAll('[role=tab]').forEach(t => t.setAttribute('aria-selected', String(t === tab)));
    group.querySelectorAll('[role=tabpanel]').forEach(p => p.hidden = p.id !== tab.getAttribute('aria-controls'));
  }
  const reveal = e.target.closest('[data-reveal]');
  if (reveal) { const on = document.body.classList.toggle('show-secrets'); reveal.querySelector('.label').textContent = on ? 'Hide' : 'Show'; }
  const close = e.target.closest('[data-dismiss]');
  if (close) close.parentElement.remove();
});
`;

// ============================================================================
// Layout
// ============================================================================
export type AppSection = 'dashboard' | 'accounts' | 'activity' | 'billing' | 'account' | 'admin';
export type SiteSection = 'product' | 'pricing' | 'docs' | 'security';

interface LayoutOpts {
  user?: User | null;
  admin?: boolean;
  active?: AppSection | SiteSection;
  flash?: { msg?: string; err?: string };
  /** Marketing pages show the site nav even to logged-in users. */
  site?: boolean;
  description?: string;
  head?: string; // extra tags (e.g. Paddle.js on /pricing)
  /** Preview a different palette (from ?palette=, outside production). */
  palette?: PaletteName;
}

const BRAND = process.env.COMPANY_NAME || 'venxr';

const footer = () => `<footer class="site-footer"><div class="container footer-grid">
  <div><a class="brand" href="/">${LOGO}<span>${esc(BRAND)}</span></a>
    <p class="small muted" style="margin-top:14px;max-width:300px">The MCP server for Meta Ads and Google Ads. Use your ad accounts from Claude, ChatGPT, Cursor and any MCP client.</p></div>
  <div><b>Product</b><a href="/#product">Features</a><a href="/#quickstart">Quickstart</a><a href="/pricing">Pricing</a><a href="/docs">Setup guides</a><a href="/docs#tools">Tool list</a></div>
  <div><b>Company</b><a href="/security">Security</a><a href="/contact">Contact us</a></div>
  <div><b>Legal</b><a href="/terms">Terms of service</a><a href="/privacy">Privacy policy</a><a href="/refunds">Cancellation &amp; refunds</a><a href="/data-deletion">Data deletion</a></div>
</div><div class="container footer-base"><span>© ${new Date().getFullYear()} ${esc(BRAND)}. All prices in USD.</span><span>Not affiliated with Meta Platforms, Inc. or Google LLC.</span></div></footer>`;

export function layout(title: string, body: string, opts: LayoutOpts = {}) {
  const { user, admin, active, flash } = opts;
  const a = (href: string, label: string, key: string, cls = '') => `<a class="link ${cls} ${active === key ? 'active' : ''}" href="${href}">${label}</a>`;
  const siteLinks = `${a('/#product', 'Product', 'product', 'hide-sm')}${a('/#quickstart', 'Quickstart', 'quick', 'hide-md')}${a('/docs', 'Docs', 'docs', 'hide-sm')}${a('/pricing', 'Pricing', 'pricing')}${a('/security', 'Security', 'security', 'hide-md')}`;
  const userChip = (u: User) => `<div class="user-chip">
          <a class="avatar" href="/dashboard/account" title="${esc(u.email)}: account settings">${u.avatar_url ? `<img src="${esc(u.avatar_url)}" alt="" referrerpolicy="no-referrer">` : esc((u.name || u.email)[0]?.toUpperCase())}</a>
          <form class="inline" method="post" action="/logout"><button class="btn btn-ghost btn-sm" title="Log out">${icon('logout', 14)}</button></form>
        </div>`;
  // Phones: the site links collapse into a menu; the app links scroll sideways next to the account chip.
  const mobileMenu = (signedIn: boolean) => `<details class="mnav"><summary aria-label="Menu">${icon('menu', 18)}</summary><div class="panel">
      <a href="/#product">Product</a><a href="/#quickstart">Quickstart</a><a href="/docs">Docs</a><a href="/pricing">Pricing</a><a href="/security">Security</a><hr>
      ${signedIn ? '<a href="/dashboard">Open dashboard</a>' : '<a href="/login">Log in</a><a href="/signup">Start free</a>'}</div></details>`;
  const nav =
    user && !opts.site
      ? `<nav class="nav"><div class="nav-scroll">
        ${a('/dashboard', 'Overview', 'dashboard')}${a('/dashboard/accounts', 'Accounts', 'accounts')}${a('/dashboard/activity', 'Activity', 'activity')}${a('/dashboard/billing', 'Billing', 'billing')}${a('/dashboard/account', 'Account', 'account')}${admin ? a('/admin', 'Admin', 'admin') : ''}
      </div>${userChip(user)}</nav>`
      : user
        ? `<nav class="nav">${siteLinks}<span class="sep"></span><a class="btn btn-dark btn-sm hide-sm" href="/dashboard">Open dashboard</a>${mobileMenu(true)}</nav>`
        : `<nav class="nav">${siteLinks}<span class="sep"></span><a class="link site-only" href="/login">Log in</a><a class="btn btn-dark btn-sm" href="/signup">Start free</a>${mobileMenu(false)}</nav>`;

  const flashHtml = [
    flash?.err ? `<div class="flash err">${icon('alert')}<span>${esc(flash.err)}</span><button data-dismiss aria-label="Dismiss">${icon('x', 14)}</button></div>` : '',
    flash?.msg ? `<div class="flash ok">${icon('check')}<span>${esc(flash.msg)}</span><button data-dismiss aria-label="Dismiss">${icon('x', 14)}</button></div>` : '',
  ].join('');

  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>${esc(title)}</title>
<meta name="description" content="${esc(opts.description ?? 'Connect Meta Ads and Google Ads to Claude, ChatGPT, Cursor and any MCP client. Analyse, build and optimise campaigns, with every call logged.')}">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="${FONTS_HREF}" rel="stylesheet">
<link rel="icon" href="data:image/svg+xml,${encodeURIComponent(logoSvg(brandHex(opts.palette)).replace('aria-hidden="true"', 'xmlns="http://www.w3.org/2000/svg"'))}">
<style>${paletteCss(opts.palette ?? ACTIVE_PALETTE)}
${CSS}</style>${opts.head ?? ''}</head>
<body>
<header class="site-header"><div class="container"><a class="brand" href="/">${opts.palette ? logoSvg(brandHex(opts.palette)) : LOGO}<span>${esc(BRAND)}</span><span class="tag">Ads MCP</span></a>${nav}</div></header>
${flashHtml ? `<div class="container">${flashHtml}</div>` : ''}
<main>${body}</main>
${footer()}
<script>${JS}</script>
</body></html>`;
}

// ============================================================================
// Auth pages
// ============================================================================
// ============================================================================
// Dashboard
// ============================================================================
const accountStatusBadge = (s: string) => {
  const cls = ['ACTIVE', 'ENABLED'].includes(s) ? 'ok' : ['DISABLED', 'CLOSED', 'UNSETTLED', 'CANCELED', 'SUSPENDED'].includes(s) ? 'danger' : 'warn';
  return `<span class="badge ${cls}">${esc(s.replace(/_/g, ' ').toLowerCase())}</span>`;
};

interface PlatformSpec {
  platform: 'meta' | 'google' | 'dv360';
  label: string;
  icon: string;
  title: string; // empty-state heading
  pitch: string; // empty-state description
  hint?: string; // small print under the connect button
  missingEnv: string;
  accountWord: string; // "ad account" / "account"
  emptyAccounts: string;
  expiryReconnectDays?: number; // Meta tokens last ~60 days; Google refreshes itself
}

const META_SPEC: PlatformSpec = {
  platform: 'meta',
  label: 'Meta Ads',
  icon: 'megaphone',
  title: 'Connect your Meta ad accounts',
  pitch:
    TOOLKIT
    ? 'Sign in with Facebook and pick the businesses and ad accounts your AI assistant may use, including Business Manager and agency client accounts. It can read performance and, when you ask, create or edit campaigns, so only share accounts you want it to manage.'
    : 'Sign in with Facebook and pick the businesses and ad accounts your AI assistant may read, including Business Manager and agency client accounts. The connector only reads: it never edits campaigns or spends money.',
  hint: "You can sign in with Facebook or a <b>Managed Meta Account</b> (work login). If you're already logged into personal Facebook, log out first or use a private window to pick a different account.",
  missingEnv: 'META_APP_ID / META_APP_SECRET',
  accountWord: 'ad account',
  emptyAccounts: 'No ad accounts were shared with us. Click <b>Reconnect</b> and select your ad accounts in the Facebook dialog.',
  expiryReconnectDays: 60,
};

const GOOGLE_SPEC: PlatformSpec = {
  platform: 'google',
  label: 'Google Ads',
  icon: 'search',
  title: 'Connect your Google Ads accounts',
  pitch:
    'Sign in with Google and allow Google Ads access. We find every account you can reach, including client accounts under manager (MCC) accounts. Your AI can read performance and, when you approve, create or edit campaigns, keywords and ads.',
  hint: 'Use the Google login that has access to your Google Ads accounts, and tick the <b>Google Ads</b> permission on the consent screen.',
  missingEnv: 'GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET',
  accountWord: 'account',
  emptyAccounts:
    'No Google Ads accounts were found for this Google login. Make sure it has access in Google Ads, then click <b>Refresh accounts</b>.',
};

const DV360_SPEC: PlatformSpec = {
  platform: 'dv360',
  label: 'Display &amp; Video 360',
  icon: 'search',
  title: 'Connect Display &amp; Video 360',
  pitch:
    'Sign in with the Google account that has access to DV360. We list every advertiser across your partners. Your AI can read campaigns, insertion orders, line items and targeting, run performance reports and, when you approve, pause, activate or change line item budgets and bids.',
  hint: 'Use the Google login that has DV360 access, and tick the <b>Display &amp; Video 360</b> and <b>reporting</b> permissions on the consent screen.',
  missingEnv: 'GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET',
  accountWord: 'advertiser',
  emptyAccounts:
    'No DV360 advertisers were found for this Google login. Make sure it has a DV360 user role on a partner or advertiser, then click <b>Refresh accounts</b>.',
};

function platformCard(spec: PlatformSpec, conn: Connection | undefined, configured: boolean) {
  const head = (badge: string) =>
    `<div class="card-head"><h2><span class="icon-tile">${icon(spec.icon, 18)}</span>${spec.label}</h2>${badge}</div>`;

  if (!conn) {
    return `<div class="card">${head('<span class="badge">Not connected</span>')}
      <div class="connect-empty">
        <div class="icon-tile">${icon('plug', 24)}</div>
        <h3>${spec.title}</h3>
        <p class="muted">${spec.pitch}</p>
        ${
          configured
            ? `<a class="btn btn-lg" href="/connect/${spec.platform}">${icon('link')} Connect ${spec.label}</a>
               ${spec.hint ? `<p class="small faint" style="margin:16px auto 0;max-width:420px">${spec.hint}</p>` : ''}`
            : `<a class="btn btn-lg" aria-disabled="true">Connect ${spec.label}</a><p class="small" style="color:var(--danger);margin-top:12px">The server is missing ${spec.missingEnv}.</p>`
        }
      </div></div>`;
  }

  const accounts = conn.metadata?.ad_accounts ?? [];
  const daysLeft =
    spec.expiryReconnectDays && conn.token_expires_at
      ? Math.floor((new Date(conn.token_expires_at).getTime() - Date.now()) / 86400000)
      : null;
  const needsReconnect = conn.status !== 'active' || (daysLeft !== null && daysLeft < 0);
  const expiringSoon = !needsReconnect && daysLeft !== null && daysLeft <= 7;
  const badge = needsReconnect
    ? '<span class="badge danger">Needs reconnect</span>'
    : expiringSoon
      ? '<span class="badge warn">Expiring soon</span>'
      : '<span class="badge ok">Connected</span>';

  const warning = needsReconnect
    ? `<div class="note" style="background:var(--danger-soft);color:var(--danger);margin:0 0 18px">${icon('alert')}<span>${spec.label} access stopped working${conn.last_error ? `: ${esc(conn.last_error)}` : ''}. Reconnect to keep your AI connected.</span></div>`
    : expiringSoon
      ? `<div class="note" style="margin:0 0 18px">${icon('alert')}<span>${spec.label} access expires in ${daysLeft} day${daysLeft === 1 ? '' : 's'}. Reconnect to extend it for another ${spec.expiryReconnectDays} days.</span></div>`
      : '';

  const plural = (n: number) => `${spec.accountWord}${n === 1 ? '' : 's'}`;
  const table = accounts.length
    ? `<div class="table-wrap"><table>
        <thead><tr><th>${spec.platform === 'meta' ? 'Ad account' : spec.platform === 'dv360' ? 'Advertiser' : 'Account'}</th><th class="hide-sm">ID</th><th>Currency</th><th>Status</th></tr></thead>
        <tbody>${accounts
          .map(
            (a) =>
              `<tr><td><b>${esc(a.name)}</b>${a.business ? `<div class="small faint">${esc(a.business)}</div>` : ''}</td><td class="mono small muted hide-sm">${esc(a.id)}</td><td>${esc(a.currency || '—')}</td><td>${accountStatusBadge(a.status)}</td></tr>`,
          )
          .join('')}</tbody></table></div>`
    : `<div class="empty">${spec.emptyAccounts}</div>`;

  return `<div class="card">${head(badge)}
    <div class="card-body">
      ${warning}
      <div class="meta-line">
        <span>Connected as <b>${esc(conn.external_account_name ?? 'user')}</b></span>
        <span><b>${accounts.length}</b> ${plural(accounts.length)}</span>
        ${daysLeft !== null && daysLeft >= 0 ? `<span>Access valid until <b>${fmtDate(conn.token_expires_at)}</b></span>` : ''}
      </div>
      ${table}
      <div class="actions" style="margin-top:20px;padding-top:18px;border-top:1px solid var(--border)">
        <form class="inline" method="post" action="/${spec.platform}/refresh-accounts"><button class="btn btn-ghost btn-sm">${icon('refresh', 14)} Refresh accounts</button></form>
        <a class="btn btn-ghost btn-sm" href="/connect/${spec.platform}">${icon('link', 14)} Reconnect</a>
        <form class="inline" method="post" action="/disconnect/${spec.platform}" onsubmit="return confirm('Disconnect ${spec.label}? Your AI assistants will lose access to these campaigns.')">
          <button class="btn btn-danger btn-sm">Disconnect</button></form>
        <span class="small faint" style="margin-left:auto;align-self:center">Accounts synced ${timeAgo(conn.metadata?.accounts_synced_at)}</span>
      </div>
    </div></div>`;
}

/** One MCP server URL per connector: everything, or a single platform. */
interface ConnectorChoice {
  id: 'all' | 'meta' | 'google-ads' | 'dv360';
  label: string;
  blurb: string;
}

function connectorPicker(mcpUrl: string, choices: ConnectorChoice[]) {
  const base = mcpUrl.replace(/\/mcp\/.*/, '/mcp');
  const secret = mcpUrl.slice(base.length + 1);
  const field = (id: string, label: string, hint: string, value: string, secretField: boolean) => `
      <label${id.endsWith('server-all') ? ' style="margin-top:0"' : ''}>${label} <span class="faint" style="font-weight:500">${hint}</span></label>
      <div class="copy-field">
        <input${secretField ? ' class="secret"' : ''} id="${id}" type="text" readonly value="${esc(value)}" aria-label="${esc(label)}" onfocus="this.select()">
        ${secretField ? `<button class="btn btn-ghost btn-sm" type="button" data-reveal><span class="label">Show</span></button>` : ''}
        <button class="btn btn-sm" type="button" data-copy="#${id}">${icon('copy', 14)}<span class="label">Copy</span></button>
      </div>`;
  return `<div data-tabs style="margin-bottom:22px">
      <div class="tabs" role="tablist" aria-label="Connector">
        ${choices.map((c, i) => `<button class="tab" role="tab" aria-selected="${i === 0}" aria-controls="conn-${c.id}">${c.label}</button>`).join('')}
      </div>
      ${choices
        .map((c, i) => {
          const server = c.id === 'all' ? base : `${base}/${c.id}`;
          const link = c.id === 'all' ? mcpUrl : `${base}/${c.id}/${secret}`;
          return `<div class="panel" role="tabpanel" id="conn-${c.id}" ${i === 0 ? '' : 'hidden'}>
            <p class="small muted" style="margin:0 0 14px">${c.blurb}</p>
            ${field(`mcp-server-${c.id}`, 'Server URL', 'for Claude, ChatGPT and other OAuth clients', server, false)}
            ${field(`mcp-url-${c.id}`, 'Private link', 'for Cursor, Gemini CLI, n8n and scripts. Keep it secret.', link, true)}
          </div>`;
        })
        .join('')}
    </div>`;
}

function linkCard(mcpUrl: string, connected: boolean, choices: ConnectorChoice[]) {
  const url = esc(mcpUrl);
  const server = esc(mcpUrl.replace(/\/mcp\/.*/, '/mcp'));
  const brand = esc((process.env.COMPANY_NAME || 'venxr').toLowerCase());
  const tabs: [string, string, string][] = [
    [
      'claude',
      'Claude',
      `<ol><li>Open <b>claude.ai</b> (or Claude Desktop) → <b>Settings → Connectors</b> → <b>Add custom connector</b>.</li>
        <li>Paste the <b>server URL</b> of the connector you picked above (e.g. <code>${server}</code>) and click <b>Connect</b>. Add several to keep platforms separate.</li>
        <li>Log in and approve. In a chat, enable the connector from the tools menu.</li></ol>
        <p class="small muted" style="margin-top:12px">Claude Code (then run <code>/mcp</code> → Authenticate):</p><pre>claude mcp add --transport http ${brand}-ads ${server}</pre>`,
    ],
    [
      'chatgpt',
      'ChatGPT',
      `<ol><li>Go to <b>Settings → Apps &amp; Connectors → Advanced</b> and turn on <b>Developer mode</b>.</li>
        <li>Click <b>Create</b> and paste the server URL of the connector you picked above (e.g. <code>${server}</code>).</li>
        <li>Choose <b>OAuth</b> authentication, save, approve access, then pick it in a new chat.</li></ol>`,
    ],
    [
      'cursor',
      'Cursor',
      `<p>Add to <code>.cursor/mcp.json</code>. This uses your private link, so no login is needed:</p><pre class="secret">{
  "mcpServers": {
    "${brand}-ads": { "url": "${url}" }
  }
}</pre>`,
    ],
    [
      'gemini',
      'Gemini CLI',
      `<p>Add this to <code>~/.gemini/settings.json</code>:</p><pre class="secret">{
  "mcpServers": {
    "${brand}-ads": { "httpUrl": "${url}" }
  }
}</pre>`,
    ],
    [
      'api',
      'n8n / API',
      `<p>Send JSON-RPC <code>POST ${server}</code> with the header <code>Authorization: Bearer &lt;your link's secret, starting vxr_&gt;</code>. See the <a href="/docs#api">API guide</a>.</p>`,
    ],
  ];

  return `<div class="card">
    <div class="card-head"><h2><span class="icon-tile">${icon('link', 18)}</span>Connect your AI</h2>
      <form class="inline" method="post" action="/mcp-link/regenerate" onsubmit="return confirm('Create a new private link? The current link will stop working everywhere you pasted it. OAuth-connected apps are not affected.')">
        <button class="btn btn-ghost btn-sm" title="Rotate private link">${icon('refresh', 14)} New private link</button></form>
    </div>
    <div class="card-body">
      ${connectorPicker(mcpUrl, choices)}
      ${
        connected
          ? ''
          : `<div class="note">${icon('alert')}<span>Connect an ad platform above first. Until then, your AI will be told the account isn't connected.</span></div>`
      }
      <div data-tabs>
        <div class="tabs" role="tablist">
          ${tabs.map(([id, label], i) => `<button class="tab" role="tab" aria-selected="${i === 0}" aria-controls="tab-${id}">${label}</button>`).join('')}
        </div>
        ${tabs.map(([id, , html], i) => `<div class="panel" role="tabpanel" id="tab-${id}" ${i === 0 ? '' : 'hidden'}>${html}</div>`).join('')}
      </div>
    </div>
  </div>`;
}

function usageCard(u: UsageSummary) {
  const max = Math.max(1, ...u.daily.map((d) => d.calls));
  const bars = u.daily
    .map((d) => {
      const pct = Math.round((d.calls / max) * 100);
      return `<div class="${d.calls ? '' : 'zero'}" style="height:${d.calls ? Math.max(pct, 4) : 3}%" title="${esc(fmtDate(d.day))}: ${d.calls} call${d.calls === 1 ? '' : 's'}"></div>`;
    })
    .join('');

  const recent = u.recent.length
    ? `<div class="table-wrap" style="margin-top:24px"><table>
        <thead><tr><th>When</th><th>Tool</th><th>Status</th><th>Time</th><th>Client</th></tr></thead>
        <tbody>${u.recent
          .slice(0, 8)
          .map(
            (r) => `<tr>
              <td class="small" title="${esc(fmtDateTime(r.created_at))}">${timeAgo(r.created_at)}</td>
              <td><code>${esc(r.tool_name)}</code></td>
              <td>${r.status === 'success' ? '<span class="badge ok">success</span>' : `<span class="badge danger" title="${esc(r.error_message)}">error</span>`}</td>
              <td class="small muted">${r.duration_ms} ms</td>
              <td class="small muted">${esc(clientName(r.client_user_agent))}</td></tr>`,
          )
          .join('')}</tbody></table></div>`
    : `<div class="empty" style="margin-top:16px">No requests yet. Add your link to an AI assistant and ask <i>"List my Meta campaigns"</i>.</div>`;

  return `<div class="card">
    <div class="card-head"><h2><span class="icon-tile">${icon('chart', 18)}</span>Usage</h2><span class="small faint">Last 14 days</span></div>
    <div class="card-body">
      <div class="stats">
        <div class="stat"><div class="v">${u.total.toLocaleString()}</div><div class="l">Tool calls, all time</div></div>
        <div class="stat"><div class="v">${u.last30.toLocaleString()}</div><div class="l">Last 30 days</div></div>
        <div class="stat"><div class="v">${u.last30 ? Math.round(((u.last30 - u.errors30) / u.last30) * 100) + '%' : '—'}</div><div class="l">Success rate</div></div>
      </div>
      <div class="bars" role="img" aria-label="Tool calls per day, last 14 days">${bars}</div>
      <div class="bars-axis"><span>${esc(fmtDate(u.daily[0]?.day))}</span><span>Today</span></div>
      ${recent}
    </div>
  </div>`;
}

/** Turns a user-agent into a friendly client name for the usage table. */
export function clientName(ua: string | null): string {
  if (!ua) return 'Unknown';
  const l = ua.toLowerCase();
  if (l.includes('claude')) return 'Claude';
  if (l.includes('openai') || l.includes('chatgpt')) return 'ChatGPT';
  if (l.includes('gemini') || l.includes('google')) return 'Gemini';
  if (l.includes('cursor')) return 'Cursor';
  if (l.includes('vscode') || l.includes('code')) return 'VS Code';
  if (l.includes('curl')) return 'curl';
  if (l.includes('node') || l.includes('python')) return 'API client';
  return ua.slice(0, 24);
}

const META_PROMPTS = TOOLKIT
  ? [
      'How did my Meta campaigns perform in the last 7 days?',
      'Which ads have the highest cost per result this month?',
      'Compare this week vs last week for my top campaign',
      'Show the targeting of my best-performing ad set',
      'Draft a new traffic campaign, but ask me before creating it',
    ]
  : [
  'List all my active Meta campaigns',
  'Which ad accounts have paused campaigns?',
  'What are the daily budgets of my running campaigns?',
  'Summarise my campaigns by objective',
];
const GOOGLE_PROMPTS = [
  'List my enabled Google Ads campaigns',
  'Compare my Meta and Google Ads campaign budgets',
];

const TOOL_DOCS = {
  meta: {
    name: 'meta_get_campaigns',
    blurb: 'Every campaign in your Meta ad accounts, grouped by account.',
    fields: ['Name, status &amp; delivery status', 'Objective, buying type &amp; bid strategy', 'Daily / lifetime budget &amp; remaining', 'Start, stop &amp; last-updated dates'],
  },
  google: {
    name: 'google_ads_get_campaigns',
    blurb: 'Every campaign in your Google Ads accounts, including MCC client accounts.',
    fields: ['Name, status &amp; serving status', 'Channel type &amp; bidding strategy', 'Budget amount'],
  },
};

/** Groups the Meta tools service's tools for the dashboard. */
const TOOL_GROUPS: { label: string; test: (n: string) => boolean }[] = [
  { label: 'Create &amp; edit (asks first)', test: (n) => /_(create|update|upload|reserve|pause|enable|remove|add|set|apply|dismiss|attach|link)(_|$)/.test(n) },
  { label: 'Performance insights &amp; reports', test: (n) => /insights|report|performance|impression|quality|rollup|top_|gaql/.test(n) },
  { label: 'Targeting, keywords &amp; audiences', test: (n) => /search|interest|targeting|audience|locale|validate|keyword|geo|language/.test(n) },
  { label: 'Pages, posts &amp; lead forms', test: (n) => /page|post|lead/.test(n) },
  { label: 'Accounts, campaigns, ad groups &amp; ads', test: () => true },
];

function toolkitDoc(names: string[], platform = 'Meta') {
  const groups = TOOL_GROUPS.map((g) => ({ label: g.label, names: [] as string[] }));
  for (const n of names) groups[TOOL_GROUPS.findIndex((g) => g.test(n))].names.push(n);
  return `<div>
    <p><b>${names.length} ${platform} tools</b></p>
    <p class="small muted" style="margin:8px 0 12px">Everything your assistant can do in your ${platform} accounts. <a href="/docs#tools">Full list</a></p>
    <div class="kv">${groups
      .filter((g) => g.names.length)
      .map((g) => `<div title="${esc(g.names.join(', '))}">${icon('check', 14)}<span>${g.label} <span class="faint">(${g.names.length})</span></span></div>`)
      .join('')}</div>
  </div>`;
}

const toolDoc = (t: (typeof TOOL_DOCS)['meta']) => `
  <div>
    <p><code>${t.name}</code></p>
    <p class="small muted" style="margin:8px 0 12px">${t.blurb}</p>
    <div class="kv">${t.fields.map((f) => `<div>${icon('check', 14)}<span>${f}</span></div>`).join('')}</div>
  </div>`;

export function dashboardPage(p: {
  user: User;
  mcpUrl: string;
  usage: UsageSummary;
  meta: Connection | undefined;
  metaConfigured: boolean;
  googleEnabled: boolean;
  google: Connection | undefined;
  googleConfigured: boolean;
  /** Tool names from the Meta tools service, when it's enabled and reachable. */
  metaTools?: string[] | null;
  googleTools?: string[] | null;
  dv360Enabled?: boolean;
  dv360?: Connection | undefined;
  dv360Tools?: string[];
  /** Pre-rendered plan usage and connected-apps cards. */
  planCard?: string;
  appsCard?: string;
}) {
  const metaOk = Boolean(p.meta && p.meta.status === 'active');
  const googleOk = Boolean(p.googleEnabled && p.google && p.google.status === 'active');
  const dv360Ok = Boolean(p.dv360Enabled && p.dv360 && p.dv360.status === 'active');
  const connected = metaOk || googleOk || dv360Ok;
  const used = p.usage.total > 0;
  const platformsLabel = p.googleEnabled ? (p.dv360Enabled ? 'Meta, Google Ads or DV360' : 'Meta or Google Ads') : 'Meta Ads';
  const connectedLabel = [metaOk && 'Meta', googleOk && 'Google Ads', dv360Ok && 'DV360'].filter(Boolean).join(' + ');
  const choices: ConnectorChoice[] = [
    { id: 'all', label: 'All platforms', blurb: 'One connector with every platform you have connected.' },
    { id: 'meta', label: 'Meta Ads', blurb: 'Only Meta (Facebook and Instagram) ads tools.' },
    ...(p.googleEnabled ? [{ id: 'google-ads' as const, label: 'Google Ads', blurb: 'Only Google Ads tools.' }] : []),
    ...(p.dv360Enabled ? [{ id: 'dv360' as const, label: 'DV360', blurb: 'Only Display &amp; Video 360 tools.' }] : []),
  ];
  const prompts = p.googleEnabled ? [...META_PROMPTS.slice(0, 3), ...GOOGLE_PROMPTS] : META_PROMPTS;
  const tools = p.googleEnabled ? [TOOL_DOCS.meta, TOOL_DOCS.google] : [TOOL_DOCS.meta];
  const step = (n: number, title: string, sub: string, done: boolean, current: boolean) =>
    `<div class="pstep ${done ? 'done' : current ? 'current' : ''}"><span class="dot">${done ? icon('check', 14) : n}</span><div><b>${title}</b><span>${sub}</span></div></div>`;

  return `<div class="container">
    <div class="page-head">
      <div><h1>Overview</h1><p class="muted">Connect ${platformsLabel}, add the server to your AI, and start asking about your campaigns.</p></div>
    </div>

    <div class="progress">
      ${step(1, `Connect ${platformsLabel}`, connected ? `Connected: ${connectedLabel}` : p.googleEnabled ? 'Connect at least one platform' : 'Sign in with Facebook', connected, !connected)}
      ${step(2, 'Connect your AI', 'Server URL or private link below', used, connected && !used)}
      ${step(3, 'Ask your AI', used ? `${p.usage.total} request${p.usage.total === 1 ? '' : 's'} so far` : 'Waiting for first request', used, false)}
    </div>

    <div class="dash">
      <div class="col">
        ${platformCard(META_SPEC, p.meta, p.metaConfigured)}
        ${p.googleEnabled ? platformCard(GOOGLE_SPEC, p.google, p.googleConfigured) : ''}
        ${p.dv360Enabled ? platformCard(DV360_SPEC, p.dv360, p.googleConfigured) : ''}
        ${linkCard(p.mcpUrl, connected, choices)}
        ${usageCard(p.usage)}
      </div>

      <aside class="col">
        ${p.planCard ?? ''}
        ${p.appsCard ?? ''}
        <div class="card card-pad">
          <h2 style="font-size:16px;margin-bottom:6px">Try asking</h2>
          <p class="small muted" style="margin-bottom:14px">Click to copy, then paste into your assistant.</p>
          <div class="list">
            ${prompts.map((q) => `<button class="prompt" type="button" data-copy="${esc(q)}"><span>${esc(q)}</span><span class="label small faint">${icon('copy', 14)}</span></button>`).join('')}
          </div>
        </div>

        <div class="card card-pad">
          <h2 style="font-size:16px;margin-bottom:14px">${tools.length > 1 || p.metaTools?.length ? 'Your tools' : 'Your tool'}</h2>
          <div style="display:grid;gap:20px">${[
            p.metaTools?.length ? toolkitDoc(p.metaTools) : toolDoc(TOOL_DOCS.meta),
            ...(p.googleEnabled ? [p.googleTools?.length ? toolkitDoc(p.googleTools, 'Google Ads') : toolDoc(TOOL_DOCS.google)] : []),
            ...(p.dv360Enabled && p.dv360Tools?.length ? [toolkitDoc(p.dv360Tools, 'DV360')] : []),
          ].join('<hr style="border:0;border-top:1px solid var(--border);margin:0">')}</div>
        </div>

        <div class="card card-pad">
          <h2 style="font-size:16px;margin-bottom:14px">Privacy &amp; security</h2>
          <div class="kv">
            <div>${icon('shield', 14)}<span>${TOOLKIT ? 'Create and edit tools change live ads and can spend budget. Your AI client asks you before running them; check each change before approving.' : 'The connector only reads data. It never edits campaigns, changes settings or spends.'}</span></div>
            <div>${icon('lock', 14)}<span>Your ${p.googleEnabled ? 'Meta and Google tokens are' : 'Meta token is'} encrypted at rest.</span></div>
            <div>${icon('key', 14)}<span>Rotate your private link or revoke an app anytime; access stops instantly.</span></div>
          </div>
        </div>
      </aside>
    </div>
  </div>`;
}
