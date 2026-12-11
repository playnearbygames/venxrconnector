import { config } from './config.js';
import type { Subscription } from './billing.js';
import { type Plan, PLANS } from './plans.js';
import type { AccountRow, CallDetail, CallLogFilters, CallLogRow } from './usage.js';
import { clientName, esc, fmtDate, fmtDateTime, icon, timeAgo } from './views.js';

/** Logged-in pages beyond the overview: Accounts, Activity (call log + trace), Billing. */

const pageHead = (title: string, sub: string, right = '') =>
  `<div class="page-head"><div><h1>${title}</h1><p class="muted">${sub}</p></div>${right}</div>`;

// ---------------- Plan usage (also on the overview) ----------------
export function planUsageCard(plan: Plan, used: number, enabledAccounts: number | null, sub: Subscription | null) {
  const pct = Math.min(100, Math.round((used / plan.calls) * 100));
  const cls = pct >= 100 ? 'full' : pct >= 80 ? 'warn' : '';
  const apct = enabledAccounts === null ? 0 : Math.min(100, Math.round((enabledAccounts / plan.accounts) * 100));
  return `<div class="card card-pad">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
      <h2 style="font-size:16px">${plan.name} plan</h2>
      <a class="btn btn-ghost btn-sm" href="${plan.id === 'agency' ? '/dashboard/billing' : '/pricing'}">${plan.id === 'agency' ? 'Manage' : 'Upgrade'}</a>
    </div>
    ${sub?.status === 'past_due' ? `<div class="note" style="background:var(--danger-soft);color:var(--danger)">${icon('alert')}<span>Your last payment failed. Update your card on the billing page to keep your plan.</span></div>` : ''}
    <div style="margin-top:16px"><div class="small" style="display:flex;justify-content:space-between"><span>Tool calls this month</span><b>${used.toLocaleString()} / ${plan.calls.toLocaleString()}</b></div>
      <div class="meter ${cls}"><div style="width:${pct}%"></div></div></div>
    ${enabledAccounts === null ? '' : `<div style="margin-top:14px"><div class="small" style="display:flex;justify-content:space-between"><span>Ad accounts enabled</span><b>${enabledAccounts} / ${plan.accounts}</b></div>
      <div class="meter"><div style="width:${apct}%"></div></div></div>`}
    <p class="small faint" style="margin-top:12px">${pct >= 100 ? 'Limit reached: calls are blocked until the 1st (UTC) or until you upgrade.' : 'Resets on the 1st of each month (UTC).'}</p>
  </div>`;
}

export function appsCard(apps: { client_id: string; client_name: string | null; created_at: Date; last_used_at: Date | null }[]) {
  return `<div class="card card-pad">
    <h2 style="font-size:16px;margin-bottom:6px">Connected AI apps</h2>
    <p class="small muted" style="margin-bottom:12px">Apps you approved with the Connect button (OAuth).</p>
    ${
      apps.length
        ? `<div class="list">${apps
            .map(
              (a) => `<div style="display:flex;align-items:center;gap:10px;justify-content:space-between">
          <div><b class="small">${esc(a.client_name || 'MCP client')}</b><div class="small faint">used ${timeAgo(a.last_used_at)}</div></div>
          <form class="inline" method="post" action="/oauth-apps/revoke" onsubmit="return confirm('Revoke access for this app?')">
            <input type="hidden" name="client_id" value="${esc(a.client_id)}"><button class="btn btn-danger btn-sm">Revoke</button></form></div>`,
            )
            .join('')}</div>`
        : `<p class="small faint">None yet. Add <code>${esc(config.baseUrl)}/mcp</code> as a connector in Claude or ChatGPT.</p>`
    }
  </div>`;
}

// ---------------- Accounts ----------------
export function accountsPage(p: { plan: Plan; rows: AccountRow[]; metaConnected: boolean; googleConnected: boolean; googleEnabled: boolean; dv360Enabled?: boolean }) {
  const enabled = p.rows.filter((r) => r.enabled).length;
  const body = p.rows.length
    ? `<form method="post" action="/dashboard/accounts" id="acct-form">
      <div class="card">
        <div class="card-head"><h2>Ad accounts</h2><span class="small muted"><b id="acct-count">${enabled}</b> of ${p.plan.accounts} enabled</span></div>
        <div class="table-wrap"><table>
          <thead><tr><th style="width:40px"></th><th>Account</th><th>Platform</th><th class="hide-sm">ID</th><th>Status</th></tr></thead>
          <tbody>${p.rows
            .map(
              (r) => `<tr><td><input type="checkbox" name="enabled" value="${esc(r.id)}" ${r.enabled ? 'checked' : ''} data-acct></td>
              <td><b>${esc(r.name)}</b>${r.business ? `<div class="small faint">${esc(r.business)}</div>` : ''}</td>
              <td><span class="badge plain">${r.platform === 'meta' ? 'Meta' : r.platform === 'dv360' ? 'DV360' : 'Google Ads'}</span></td>
              <td class="mono small muted hide-sm">${esc(r.id)}</td>
              <td class="small muted">${esc((r.status ?? '').toString().replace(/_/g, ' ').toLowerCase() || '—')}</td></tr>`,
            )
            .join('')}</tbody></table></div>
        <div class="pager" style="justify-content:space-between">
          <span class="small muted">Calls that name an account that isn't enabled are blocked and logged.</span>
          <div class="actions"><a class="btn btn-ghost btn-sm" href="/pricing">Need more accounts?</a><button class="btn btn-sm">Save</button></div>
        </div>
      </div></form>
      <script>
        (() => { const max = ${p.plan.accounts}; const boxes = [...document.querySelectorAll('[data-acct]')];
          const sync = () => { const n = boxes.filter(b => b.checked).length; document.getElementById('acct-count').textContent = n;
            boxes.forEach(b => b.disabled = !b.checked && n >= max); };
          boxes.forEach(b => b.addEventListener('change', sync)); sync(); })();
      </script>`
    : `<div class="card"><div class="connect-empty"><div class="icon-tile">${icon('plug', 24)}</div><h3>No ad accounts yet</h3>
        <p class="muted">Connect Meta${p.googleEnabled ? (p.dv360Enabled ? ', Google Ads or DV360' : ' or Google Ads') : ''} on the overview page, then choose which accounts the AI may use.</p>
        <a class="btn" href="/dashboard">Go to overview</a></div></div>`;
  return `<div class="container" style="padding-bottom:40px">
    ${pageHead('Accounts', `Choose which ad accounts your AI may use. The ${p.plan.name} plan allows ${p.plan.accounts}.`)}
    <div style="margin-top:12px">${body}</div>
  </div>`;
}

// ---------------- Activity (call log) ----------------
export const statusBadge = (s: string) =>
  s === 'success' ? '<span class="badge ok">success</span>' : s === 'blocked' ? '<span class="badge blocked">blocked</span>' : '<span class="badge danger">error</span>';

const whoCalled = (r: Pick<CallLogRow, 'auth_kind' | 'oauth_client' | 'client_user_agent'>) =>
  r.auth_kind === 'oauth' && r.oauth_client ? r.oauth_client : clientName(r.client_user_agent);

export function activityPage(p: {
  base: string; // /dashboard/activity or /admin/calls
  admin?: boolean;
  embedded?: boolean;
  rows: CallLogRow[];
  total: number;
  page: number;
  pages: number;
  filters: CallLogFilters;
  tools: string[];
  retentionDays: number;
  stats: { total: number; errors: number; blocked: number; last24: number; p50: number | null; p95: number | null; byPlatform: { platform: string; calls: number }[]; topTools: { tool_name: string; calls: number; errors: number; avg_ms: number }[] };
}) {
  const f = p.filters;
  const qs = (page: number) => {
    const u = new URLSearchParams();
    for (const [k, v] of Object.entries({ ...f, page })) if (v) u.set(k, String(v));
    return `${p.base}?${u}`;
  };
  const opt = (v: string, label: string, cur?: string) => `<option value="${esc(v)}" ${cur === v ? 'selected' : ''}>${esc(label)}</option>`;
  const rate = p.stats.total ? Math.round(((p.stats.total - p.stats.errors - p.stats.blocked) / p.stats.total) * 100) + '%' : '—';
  // Embedded (inside the admin panel): no container or heading of its own.
  const [open, close] = p.embedded ? ['<div>', '</div>'] : ['<div class="container" style="padding-bottom:40px">', '</div>'];
  return `${open}
    ${p.embedded ? '' : pageHead(p.admin ? 'All tool calls' : 'Activity', `Every MCP tool call${p.admin ? ' across all users' : ' your AI made'}, kept for ${p.retentionDays} days. Click a row to see its full trace.`)}
    <div class="stats" style="grid-template-columns:repeat(auto-fit,minmax(150px,1fr));margin:14px 0">
      <div class="stat"><div class="v">${p.stats.total.toLocaleString()}</div><div class="l">Calls (${p.retentionDays}d)</div></div>
      <div class="stat"><div class="v">${p.stats.last24.toLocaleString()}</div><div class="l">Last 24 hours</div></div>
      <div class="stat"><div class="v">${rate}</div><div class="l">Success rate</div></div>
      <div class="stat"><div class="v">${p.stats.blocked}</div><div class="l">Blocked by limits</div></div>
      <div class="stat"><div class="v">${p.stats.p50 ?? '—'}<span class="small muted"> / ${p.stats.p95 ?? '—'} ms</span></div><div class="l">Median / p95 duration</div></div>
    </div>
    <div class="card">
      <div class="card-head">
        <form class="filters" method="get" action="${p.base}">
          <input class="input" name="q" placeholder="Search tool, error, account${p.admin ? ', email' : ''}" value="${esc(f.q ?? '')}">
          <select class="input" name="platform">${opt('', 'All platforms', f.platform)}${opt('meta', 'Meta', f.platform)}${opt('google', 'Google Ads', f.platform)}${opt('dv360', 'DV360', f.platform)}</select>
          <select class="input" name="status">${opt('', 'Any status', f.status)}${opt('success', 'Success', f.status)}${opt('error', 'Error', f.status)}${opt('blocked', 'Blocked', f.status)}</select>
          <select class="input" name="tool">${opt('', 'All tools', f.tool)}${p.tools.map((t) => opt(t, t, f.tool)).join('')}</select>
          <button class="btn btn-sm">Filter</button>${Object.values(f).some(Boolean) ? `<a class="btn btn-ghost btn-sm" href="${p.base}">Clear</a>` : ''}
        </form>
        <span class="small muted">${p.total.toLocaleString()} calls</span>
      </div>
      <div class="table-wrap"><table>
        <thead><tr><th>When</th>${p.admin ? '<th>User</th>' : ''}<th>Tool</th><th>Status</th><th class="hide-sm">Account</th><th class="hide-sm">Client</th><th>Time</th><th class="hide-sm">API calls</th></tr></thead>
        <tbody>${
          p.rows
            .map(
              (r) => `<tr class="clickable" onclick="location.href='${p.base}/${esc(r.id)}'">
            <td class="small" title="${esc(fmtDateTime(r.created_at))}">${timeAgo(r.created_at)}</td>
            ${p.admin ? `<td class="small">${esc(r.user_email ?? '—')}</td>` : ''}
            <td><code>${esc(r.tool_name)}</code>${r.error_message ? `<div class="small faint" style="max-width:420px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.error_message)}</div>` : ''}</td>
            <td>${statusBadge(r.status)}</td>
            <td class="mono small muted hide-sm">${esc(r.account_id ?? '—')}</td>
            <td class="small muted hide-sm">${esc(whoCalled(r))}</td>
            <td class="small muted">${r.duration_ms ?? '—'} ms</td>
            <td class="small muted hide-sm">${r.upstream_count || '—'}</td></tr>`,
            )
            .join('') || `<tr><td colspan="${p.admin ? 8 : 7}" class="empty">No calls match. Ask your AI something like <i>"List my active campaigns"</i>.</td></tr>`
        }</tbody></table></div>
      ${p.pages > 1 ? `<div class="pager"><span class="small muted">Page ${p.page} of ${p.pages}</span>
        ${p.page > 1 ? `<a class="btn btn-ghost btn-sm" href="${esc(qs(p.page - 1))}">Previous</a>` : ''}
        ${p.page < p.pages ? `<a class="btn btn-ghost btn-sm" href="${esc(qs(p.page + 1))}">Next</a>` : ''}</div>` : ''}
    </div>
    ${
      p.stats.topTools.length
        ? `<div class="card" style="margin-top:16px"><div class="card-head"><h2>Top tools</h2></div><div class="table-wrap"><table>
        <thead><tr><th>Tool</th><th>Calls</th><th>Errors</th><th>Avg time</th></tr></thead><tbody>
        ${p.stats.topTools.map((t) => `<tr><td><a href="${p.base}?tool=${encodeURIComponent(t.tool_name)}"><code>${esc(t.tool_name)}</code></a></td><td>${t.calls}</td><td>${t.errors}</td><td class="small muted">${t.avg_ms} ms</td></tr>`).join('')}
        </tbody></table></div></div>`
        : ''
    }
  ${close}`;
}

const pretty = (v: unknown) => esc(JSON.stringify(v, null, 2) ?? 'null');

export function callDetailPage(c: CallDetail, back: string, admin = false) {
  const upstream = (c.upstream_calls ?? []) as { method?: string; url?: string; params?: unknown }[];
  return `<div class="container" style="padding-bottom:40px">
    <div class="page-head"><div>
      <a class="small" href="${back}">${icon('arrow', 12)} Back to ${admin ? 'all calls' : 'activity'}</a>
      <h1 style="margin-top:8px"><code style="font-size:22px">${esc(c.tool_name)}</code></h1>
      <p class="muted">${esc(fmtDateTime(c.created_at))} · ${statusBadge(c.status)}</p></div></div>
    <div class="dash" style="margin-top:12px">
      <div class="col">
        ${c.error_message ? `<div class="card card-pad"><h2 style="font-size:16px;margin-bottom:8px">${c.status === 'blocked' ? 'Why it was blocked' : 'Error'}</h2><pre style="white-space:pre-wrap">${esc(c.error_message)}</pre></div>` : ''}
        <div class="card card-pad"><h2 style="font-size:16px">Arguments</h2><pre class="json">${pretty(c.arguments)}</pre></div>
        <div class="card card-pad"><h2 style="font-size:16px">Response <span class="small faint">${c.response_bytes ? `${(c.response_bytes / 1024).toFixed(1)} KB` : ''}${(c.response_body as any)?.truncated ? ' · truncated' : ''}</span></h2><pre class="json">${pretty(c.response_body)}</pre></div>
        <div class="card card-pad"><h2 style="font-size:16px;margin-bottom:12px">Upstream API calls (${upstream.length})</h2>
          ${
            upstream.length
              ? `<div class="upstream">${upstream
                  .map((u, i) => `<div class="u"><span class="faint">#${i + 1}</span> <span class="m">${esc(u.method ?? '')}</span><span class="mono">${esc(u.url ?? '')}</span>${u.params ? `<pre class="json" style="margin-top:8px">${pretty(u.params)}</pre>` : ''}</div>`)
                  .join('')}</div>`
              : '<p class="small muted">No platform API requests were recorded for this call.</p>'
          }
        </div>
      </div>
      <aside class="col"><div class="card card-pad"><div class="kv">
        ${admin ? `<div>${icon('key', 14)}<span>User: <b>${esc(c.user_email ?? '—')}</b></span></div>` : ''}
        <div>${icon('plug', 14)}<span>Platform: <b>${esc(c.platform === 'google' ? 'Google Ads' : c.platform === 'dv360' ? 'Display & Video 360' : c.platform === 'meta' ? 'Meta' : (c.platform ?? '—'))}</b></span></div>
        <div>${icon('megaphone', 14)}<span>Ad account: <b class="mono">${esc(c.account_id ?? '—')}</b></span></div>
        <div>${icon('chat', 14)}<span>Client: <b>${esc(whoCalled(c))}</b> via ${c.auth_kind === 'oauth' ? 'OAuth' : 'private link'}</span></div>
        <div>${icon('bolt', 14)}<span>Duration: <b>${c.duration_ms ?? '—'} ms</b></span></div>
        <div>${icon('search', 14)}<span>Request ID: <span class="mono small">${esc(c.request_id ?? '—')}</span></span></div>
        ${c.client_user_agent ? `<div>${icon('link', 14)}<span class="small muted" style="word-break:break-all">${esc(c.client_user_agent)}</span></div>` : ''}
      </div></div></aside>
    </div>
  </div>`;
}

// ---------------- Billing ----------------
export function billingPage(p: { plan: Plan; sub: Subscription | null; used: number; billingReady: boolean; email: string }) {
  // A cancelled subscription no longer grants a plan: show it as history, not as the current plan.
  // A one-time pass past its end date is over too, even though its status stays 'active'.
  const over = (x: Subscription) =>
    x.status === 'canceled' || (x.provider === 'dodo_once' && Boolean(x.current_period_end) && new Date(x.current_period_end!).getTime() <= Date.now());
  const s = p.sub && !over(p.sub) ? p.sub : null;
  const ended = p.sub && over(p.sub) ? p.sub : null;
  const statusText: Record<string, string> = { active: 'Active', trialing: 'Trial', past_due: 'Payment failed', paused: 'Paused' };
  const periodLine = (x: Subscription) =>
    x.current_period_end ? ` · ${x.cancel_at_period_end ? 'ends' : 'renews'} ${fmtDate(x.current_period_end)}` : '';
  const subCard = s
    ? `<div class="card card-pad">
        <div style="display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:center">
          <div><h2 style="font-size:20px">${PLANS[s.plan]?.name ?? s.plan} · ${s.billing_interval === 'year' ? 'yearly' : 'monthly'}</h2>
            <p class="muted small" style="margin-top:4px">${statusText[s.status] ?? s.status}${periodLine(s)}</p></div>
          <div class="actions">
            <form class="inline" method="post" action="/billing/portal"><button class="btn">${icon('key', 14)} Manage billing</button></form>
            <a class="btn btn-ghost" href="/pricing">Change plan</a>
          </div>
        </div>
        <p class="small faint" style="margin-top:14px">${s.provider === 'dodo_once' ? 'Paid once: this plan does not renew. Buy it again on the pricing page to extend it. Receipts are in the' : 'Update your card, download invoices, or cancel in the'} ${esc(config.company.paymentProcessor)} billing portal. ${esc(config.company.paymentProcessor)} is our Merchant of Record and appears on your statement.</p>
      </div>`
    : ended
      ? `<div class="card card-pad">
        <div style="display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:center">
          <div><h2 style="font-size:20px">You're on the Free plan</h2>
            <p class="muted small" style="margin-top:4px">Your ${PLANS[ended.plan]?.name ?? ended.plan} subscription ended${ended.current_period_end ? ` on ${fmtDate(ended.current_period_end)}` : ''}.</p></div>
          <div class="actions">
            <a class="btn" href="/pricing">${icon('bolt', 14)} Resubscribe</a>
            <form class="inline" method="post" action="/billing/portal"><button class="btn btn-ghost">Past invoices</button></form>
          </div>
        </div>
      </div>`
      : `<div class="card card-pad">
        <h2 style="font-size:20px">You're on the Free plan</h2>
        <p class="muted" style="margin:6px 0 16px">${PLANS.free.calls} tool calls a month and ${PLANS.free.accounts} ad account. Upgrade for more calls, more accounts and longer call history.</p>
        <a class="btn" href="/pricing">${icon('bolt', 14)} See plans</a>
      </div>`;
  return `<div class="container" style="padding-bottom:40px">
    ${pageHead('Billing', 'Your plan, invoices and account.')}
    <div class="dash" style="margin-top:12px">
      <div class="col">
        ${subCard}
        <div class="card card-pad" style="border-color:color-mix(in srgb,var(--danger) 35%,var(--border))">
          <h2 style="font-size:16px">Delete account</h2>
          <p class="small muted" style="margin:6px 0 14px">Cancels your subscription and permanently deletes your account, connections, MCP links and call log. This can't be undone.</p>
          <form method="post" action="/account/delete" onsubmit="return prompt('Type DELETE to permanently delete ${esc(p.email)}') === 'DELETE'">
            <button class="btn btn-danger btn-sm">Delete my account</button></form>
        </div>
      </div>
      <aside class="col">${planUsageCard(p.plan, p.used, null, s)}</aside>
    </div>
  </div>`;
}
