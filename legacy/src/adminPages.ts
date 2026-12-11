import { PLANS, type PlanId } from './plans.js';
import type { AdminUserRow } from './admin.js';
import { esc, fmtDate, fmtDateTime, icon, timeAgo } from './views.js';
import { statusBadge } from './appPages.js';
import { ACTION_LABEL, type AdminAction } from './adminActions.js';

/** Admin panel pages: Overview · Users · User detail · Connections · Usage · Billing · AI apps · System. */

export type AdminTab = 'overview' | 'users' | 'connections' | 'usage' | 'billing' | 'apps' | 'system' | 'calls';

const TABS: [AdminTab, string, string][] = [
  ['overview', 'Overview', '/admin'],
  ['users', 'Users', '/admin/users'],
  ['connections', 'Connections', '/admin/connections'],
  ['usage', 'Usage', '/admin/usage'],
  ['calls', 'All calls', '/admin/calls'],
  ['billing', 'Billing', '/admin/billing'],
  ['apps', 'AI apps', '/admin/apps'],
  ['system', 'System', '/admin/system'],
];

export const adminShell = (tab: AdminTab, title: string, sub: string, body: string, right = '') => `
<div class="container" style="padding-bottom:40px">
  <div class="page-head"><div><h1>${title}</h1><p class="muted">${sub}</p></div>${right}</div>
  <nav class="admin-tabs" aria-label="Admin sections">${TABS.map(([id, label, href]) => `<a href="${href}" class="${id === tab ? 'on' : ''}">${label}</a>`).join('')}</nav>
  ${body}
</div>`;

const n = (v: number | null | undefined) => (v ?? 0).toLocaleString('en-US');
const usd = (v: number) => `$${Math.round(v).toLocaleString('en-US')}`;
const pct = (a: number, b: number) => (b ? `${Math.round((a / b) * 100)}%` : '—');
const kpi = (label: string, value: string, hint = '', tone = '') =>
  `<div class="kpi ${tone}"><div class="l">${label}</div><div class="v">${value}</div>${hint ? `<div class="h">${hint}</div>` : ''}</div>`;
const platformBadge = (p: string, status = 'active') =>
  `<span class="badge ${status === 'active' ? 'ok' : 'danger'} plain">${p === 'meta' ? 'Meta' : p === 'google' ? 'Google' : p === 'dv360' ? 'DV360' : esc(p)}${status === 'active' ? '' : ' · reconnect'}</span>`;
const planBadge = (plan: string, status?: string | null) => {
  const tone = plan === 'free' ? 'plain' : status === 'past_due' ? 'warn' : 'ok';
  return `<span class="badge ${tone}">${esc(PLANS[plan as PlanId]?.name ?? plan)}${status && status !== 'active' && plan !== 'free' ? ` · ${esc(status.replace('_', ' '))}` : ''}</span>`;
};
const meter = (p: number) => `<div class="meter ${p >= 100 ? 'full' : p >= 80 ? 'warn' : ''}" style="margin-top:4px;height:6px"><div style="width:${Math.min(100, p)}%"></div></div>`;
const userLink = (id: string, email: string) => `<a href="/admin/users/${esc(id)}">${esc(email)}</a>`;

/** One admin action form. `confirm` asks in the browser first; destructive actions also re-check on the server. */
const actionForm = (userId: string, action: AdminAction, label: string, opts: { fields?: string; cls?: string; confirm?: string } = {}) =>
  `<form method="post" action="/admin/users/${esc(userId)}/actions" class="act-form"${opts.confirm ? ` onsubmit="return confirm(${esc(JSON.stringify(opts.confirm))})"` : ''}>
    <input type="hidden" name="action" value="${action}">${opts.fields ?? ''}<button class="btn btn-sm ${opts.cls ?? 'btn-ghost'}">${label}</button></form>`;

const describe = (a: { action: AdminAction; details: any }) => {
  const d = a.details ?? {};
  const bits = [
    d.plan && `${PLANS[d.plan as PlanId]?.name ?? d.plan}${d.months ? ` · ${d.months === 'forever' ? 'no end date' : `${d.months} mo`}` : ''}`,
    d.platform && (d.platform === 'meta' ? 'Meta Ads' : 'Google Ads'),
    d.client_name,
    d.reason && `“${d.reason}”`,
    d.oauth_tokens !== undefined && `${d.oauth_tokens} OAuth tokens, ${d.private_links} links`,
    d.sessions !== undefined && `${d.sessions} sessions`,
  ].filter(Boolean);
  return `${ACTION_LABEL[a.action] ?? a.action}${bits.length ? ` <span class="faint">· ${esc(bits.join(' · '))}</span>` : ''}`;
};

/** Stacked daily bars drawn to one scale. */
function stackedBars(days: { day: string; [k: string]: number | string }[], keys: [string, string, string][], height = 120) {
  const totals = days.map((d) => keys.reduce((s, [k]) => s + Number(d[k] ?? 0), 0));
  const max = Math.max(1, ...totals);
  const w = 100 / days.length;
  const bars = days
    .map((d, i) => {
      let y = height;
      return keys
        .map(([k, , cls]) => {
          const v = Number(d[k] ?? 0);
          if (!v) return '';
          const h = Math.max(1.5, (v / max) * (height - 4));
          y -= h;
          return `<rect class="${cls}" x="${(i * w + w * 0.15).toFixed(2)}%" y="${y.toFixed(1)}" width="${(w * 0.7).toFixed(2)}%" height="${h.toFixed(1)}"><title>${esc(fmtDate(d.day))}: ${v} ${k}</title></rect>`;
        })
        .join('');
    })
    .join('');
  return `<svg class="chart" viewBox="0 0 100 ${height}" preserveAspectRatio="none" role="img" aria-label="Daily values, last ${days.length} days" style="height:${height}px">
      <line class="grid" x1="0" x2="100%" y1="${height / 2}" y2="${height / 2}"/>${bars}</svg>
    <div class="chart-axis"><span>${esc(fmtDate(days[0]?.day))}</span><span class="tnum">max ${n(max)}/day</span><span>Today</span></div>
    <div class="legend">${keys.map(([k, label, cls]) => `<span><i class="${cls}"></i>${label}</span>`).join('')}</div>`;
}

const hbar = (label: string, value: number, max: number, extra = '') =>
  `<div class="hbar"><div class="hl"><span>${label}</span><span class="tnum">${n(value)}${extra}</span></div><div class="ht"><div style="width:${max ? Math.max(2, (value / max) * 100) : 0}%"></div></div></div>`;

// ============================================================================
// Overview
// ============================================================================
export function adminOverviewPage(d: Awaited<ReturnType<typeof import('./admin.js').adminOverview>>) {
  const k = d.k as Record<string, number>;
  const planMax = Math.max(1, ...Object.values(d.planCounts));
  const clientMax = Math.max(1, ...d.clients.map((c) => c.calls));
  return `
  <div class="kpis">
    ${kpi('Users', n(k.users), `+${n(k.signups7)} this week · +${n(k.signups30)} in 30 days`)}
    ${kpi('Active users', `${n(k.dau)} / ${n(k.wau)} / ${n(k.mau)}`, 'day / week / month (made a call)')}
    ${kpi('Paying customers', n(d.paying), `${d.pastDue ? `${d.pastDue} payment failed · ` : `${pct(d.paying, k.users ?? 0)} of users · `}${n(d.comped)} on a free plan`, d.pastDue ? 'warn' : '')}
    ${kpi('MRR', usd(d.mrr), `ARR ${usd(d.mrr * 12)}`)}
    ${kpi('Calls', n(k.calls_today), `today · ${n(k.calls7)} in 7 days · ${n(k.calls30)} in 30`)}
    ${kpi('Error rate (30d)', pct(k.errors30 ?? 0, k.calls30 ?? 0), `${n(k.errors30)} errors · ${n(k.blocked30)} blocked`, (k.errors30 ?? 0) / Math.max(1, k.calls30 ?? 0) > 0.05 ? 'warn' : '')}
    ${kpi('Connected', `${n(k.meta_users)} Meta · ${n(k.google_users)} Google`, `${n(k.connected_users)} users with any platform`)}
    ${kpi('Needs attention', `${n(k.needs_reconnect)} · ${n(k.expiring7)}`, 'need reconnect · token expires within 7 days', (k.needs_reconnect ?? 0) > 0 ? 'warn' : '')}
  </div>

  <div class="admin-grid">
    <div class="card"><div class="card-head"><h2>Tool calls per day</h2><span class="small faint">30 days · p95 ${k.p95_7 ?? '—'} ms (7d)</span></div>
      <div class="card-body">${stackedBars(d.series as any, [['success', 'Success', 's-ok'], ['error', 'Error', 's-err'], ['blocked', 'Blocked', 's-warn']])}</div></div>
    <div class="card"><div class="card-head"><h2>Sign-ups per day</h2><span class="small faint">30 days</span></div>
      <div class="card-body">${stackedBars(d.signups as any, [['n', 'Sign-ups', 's-brand']])}</div></div>
  </div>

  <div class="admin-grid three">
    <div class="card"><div class="card-head"><h2>Plans</h2><a class="small" href="/admin/billing">Billing</a></div><div class="card-body">
      ${(['free', 'starter', 'pro', 'agency'] as PlanId[]).map((p) => hbar(PLANS[p].name, d.planCounts[p] ?? 0, planMax)).join('')}</div></div>
    <div class="card"><div class="card-head"><h2>AI clients</h2><span class="small faint">30 days</span></div><div class="card-body">
      ${d.clients.slice(0, 6).map((c) => hbar(esc(c.client), c.calls, clientMax, ` <span class="faint">· ${pct(c.oauth, c.calls)} OAuth</span>`)).join('') || '<p class="small muted">No calls yet.</p>'}
      <p class="small faint" style="margin-top:8px">${n(k.oauth_users)} users connected with OAuth · ${n(k.link_users)} with a private link</p></div></div>
    <div class="card"><div class="card-head"><h2>Near their limit</h2><span class="small faint">upgrade prospects</span></div><div class="card-body">
      ${d.nearLimit.map((u) => `<div class="row-item"><div style="min-width:0">${userLink(u.id, u.email)}<div class="small faint">${esc(PLANS[u.plan as PlanId]?.name)} · ${n(u.used)} / ${n(u.limit)}</div>${meter(u.pct)}</div><b class="tnum">${u.pct}%</b></div>`).join('') || '<p class="small muted">Nobody is above 80% of their plan.</p>'}</div></div>
  </div>

  <div class="admin-grid three">
    <div class="card"><div class="card-head"><h2>Top users</h2><span class="small faint">30 days</span></div><div class="table-wrap"><table>
      <thead><tr><th>User</th><th>Calls</th><th>Errors</th><th>Last</th></tr></thead><tbody>
      ${d.topUsers.map((u) => `<tr><td class="ell">${userLink(u.id, u.email)}</td><td class="tnum">${n(u.calls)}</td><td class="tnum">${n(u.errors)}</td><td class="small muted">${timeAgo(u.last_call)}</td></tr>`).join('') || '<tr><td colspan="4" class="empty">No calls yet</td></tr>'}
      </tbody></table></div></div>
    <div class="card"><div class="card-head"><h2>Top tools</h2><a class="small" href="/admin/usage">All usage</a></div><div class="table-wrap"><table>
      <thead><tr><th>Tool</th><th>Calls</th><th>Err</th><th>p95</th></tr></thead><tbody>
      ${d.topTools.map((t) => `<tr><td class="ell"><code>${esc(t.tool_name)}</code></td><td class="tnum">${n(t.calls)}</td><td class="tnum">${n(t.errors)}</td><td class="small muted tnum">${t.p95 ?? '—'}</td></tr>`).join('') || '<tr><td colspan="4" class="empty">No calls yet</td></tr>'}
      </tbody></table></div></div>
    <div class="card"><div class="card-head"><h2>Recent errors</h2><a class="small" href="/admin/calls?status=error">All errors</a></div><div class="card-body" style="padding-top:8px">
      ${d.errors.map((e) => `<a class="row-item link-row" href="/admin/calls/${esc(e.id)}"><div style="min-width:0"><code>${esc(e.tool_name)}</code><div class="small faint ell">${esc(e.email ?? '—')} · ${esc(e.error_message ?? '')}</div></div><span class="small faint">${timeAgo(e.created_at)}</span></a>`).join('') || '<p class="small muted">No errors.</p>'}
    </div></div>
  </div>`;
}

// ============================================================================
// Users
// ============================================================================
export interface UserFilters {
  q?: string;
  plan?: string;
  platform?: string;
  state?: string;
  sort?: string;
}

export function adminUsersPage(rows: AdminUserRow[], all: AdminUserRow[], f: UserFilters) {
  const opt = (v: string, label: string, cur?: string) => `<option value="${v}" ${cur === v ? 'selected' : ''}>${label}</option>`;
  const counts = {
    total: all.length,
    paying: all.filter((u) => u.plan !== 'free').length,
    connected: all.filter((u) => u.conns.length).length,
    active30: all.filter((u) => u.last_call && Date.now() - new Date(u.last_call).getTime() < 30 * 864e5).length,
    reconnect: all.filter((u) => u.conns.some((c) => c.status !== 'active')).length,
  };
  return `
  <div class="kpis small-kpis">
    ${kpi('All users', n(counts.total))}${kpi('Paying', n(counts.paying))}${kpi('Connected a platform', n(counts.connected))}
    ${kpi('Active (30d)', n(counts.active30))}${kpi('Need reconnect', n(counts.reconnect), '', counts.reconnect ? 'warn' : '')}
  </div>
  <div class="card">
    <div class="card-head">
      <form class="filters" method="get" action="/admin/users">
        <input class="input" name="q" placeholder="Search email" value="${esc(f.q ?? '')}" aria-label="Search email">
        <select class="input" name="plan" aria-label="Plan">${opt('', 'Any plan', f.plan)}${(['free', 'starter', 'pro', 'agency'] as PlanId[]).map((p) => opt(p, PLANS[p].name, f.plan)).join('')}</select>
        <select class="input" name="platform" aria-label="Platform">${opt('', 'Any platform', f.platform)}${opt('meta', 'Meta connected', f.platform)}${opt('google', 'Google connected', f.platform)}${opt('dv360', 'DV360 connected', f.platform)}${opt('none', 'Nothing connected', f.platform)}</select>
        <select class="input" name="state" aria-label="State">${opt('', 'Any state', f.state)}${opt('active', 'Active in 30 days', f.state)}${opt('inactive', 'Inactive 30+ days', f.state)}${opt('near', 'Near limit (80%+)', f.state)}${opt('reconnect', 'Needs reconnect', f.state)}${opt('suspended', 'Suspended', f.state)}${opt('comp', 'Free (comp) plan', f.state)}</select>
        <select class="input" name="sort" aria-label="Sort">${opt('new', 'Newest', f.sort)}${opt('calls', 'Most calls this month', f.sort)}${opt('total', 'Most calls overall', f.sort)}${opt('last', 'Recently active', f.sort)}</select>
        <button class="btn btn-sm">Apply</button>${Object.values(f).some(Boolean) ? '<a class="btn btn-ghost btn-sm" href="/admin/users">Clear</a>' : ''}
      </form>
      <span class="small muted">${n(rows.length)} of ${n(all.length)}</span>
    </div>
    <div class="table-wrap"><table class="admin-table">
      <thead><tr><th>User</th><th>Plan</th><th>Platforms</th><th>This month</th><th>All time</th><th>Errors 30d</th><th>Access</th><th>Last active</th><th>Joined</th></tr></thead>
      <tbody>${
        rows
          .map(
            (u) => `<tr>
          <td class="ell">${userLink(u.id, u.email)}${u.is_super ? ' <span class="badge ok">super admin</span>' : u.is_admin ? ' <span class="badge plain">admin</span>' : ''}${u.suspended_at ? ' <span class="badge danger">suspended</span>' : ''}</td>
          <td>${planBadge(u.plan, u.comp ? null : u.sub_status)}${u.comp ? ' <span class="badge plain">free</span>' : ''}</td>
          <td>${u.conns.length ? u.conns.map((c) => `${platformBadge(c.platform, c.status)} <span class="small faint">${c.accounts} acct</span>`).join('<br>') : '<span class="small faint">none</span>'}</td>
          <td style="min-width:120px"><span class="tnum">${n(u.calls_month)}</span> <span class="small faint">/ ${n(u.limit)}</span>${meter(u.pct)}</td>
          <td class="tnum">${n(u.calls_total)}</td>
          <td class="tnum ${u.errors_30 ? '' : 'faint'}">${n(u.errors_30)}</td>
          <td class="small">${u.oauth_apps ? `${u.oauth_apps} OAuth app${u.oauth_apps === 1 ? '' : 's'}` : ''}${u.oauth_apps && u.link_last_used ? '<br>' : ''}${u.link_last_used ? `link ${timeAgo(u.link_last_used)}` : ''}${!u.oauth_apps && !u.link_last_used ? '<span class="faint">not set up</span>' : ''}</td>
          <td class="small muted">${u.last_call ? timeAgo(u.last_call) : '—'}</td>
          <td class="small muted">${fmtDate(u.created_at)}</td></tr>`,
          )
          .join('') || '<tr><td colspan="9" class="empty">No users match these filters.</td></tr>'
      }</tbody></table></div>
  </div>`;
}

// ============================================================================
// User detail
// ============================================================================
export function adminUserPage(
  d: NonNullable<Awaited<ReturnType<typeof import('./admin.js').adminUserDetail>>>,
  audit: { admin_email: string; action: AdminAction; details: any; created_at: Date }[],
  viewer: { id: string; isSuper: boolean },
  targetIsSuper: boolean,
) {
  const self = d.user.id === viewer.id;
  // Super admins (ADMIN_EMAILS) are protected; only super admins manage roles and deletions.
  const locked = !self && targetIsSuper;
  const u = d.user;
  const usedPct = Math.round((d.totals.month / d.plan.calls) * 100);
  const sub = d.subs[0];
  const toolMax = Math.max(1, ...d.tools.map((t) => t.calls));
  const clientMax = Math.max(1, ...d.clients.map((c) => c.calls));
  const conn = (c: any) => {
    const accts: any[] = c.metadata?.ad_accounts ?? [];
    const enabled: string[] | null = Array.isArray(c.metadata?.enabled_accounts) ? c.metadata.enabled_accounts : null;
    const daysLeft = c.token_expires_at ? Math.floor((new Date(c.token_expires_at).getTime() - Date.now()) / 864e5) : null;
    return `<div class="card"><div class="card-head"><h2>${c.platform === 'meta' ? 'Meta Ads' : 'Google Ads'} ${platformBadge(c.platform, c.status)}</h2>
        <span class="actions" style="align-items:center"><span class="small faint">connected ${fmtDate(c.created_at)}</span>
        ${locked ? '' : actionForm(u.id, 'disconnect_platform', 'Disconnect', { fields: `<input type="hidden" name="platform" value="${esc(c.platform)}">`, cls: 'btn-danger', confirm: `Disconnect ${c.platform === 'meta' ? 'Meta Ads' : 'Google Ads'} for ${u.email}? Their stored tokens are deleted and their AI loses access until they reconnect.` })}</span></div>
      <div class="card-body">
        <div class="meta-line"><span>As <b>${esc(c.external_account_name ?? '—')}</b> <span class="faint mono">${esc(c.external_account_id ?? '')}</span></span>
          <span><b>${accts.length}</b> ad accounts${enabled ? ` · <b>${enabled.length}</b> enabled` : ' · default selection'}</span>
          ${daysLeft !== null ? `<span>Token ${daysLeft < 0 ? '<b style="color:var(--danger)">expired</b>' : `expires in <b>${daysLeft} days</b>`}</span>` : ''}</div>
        ${c.last_error ? `<div class="note" style="margin:0 0 10px;background:var(--danger-soft);color:var(--danger)">${icon('alert')}<span>${esc(c.last_error)}</span></div>` : ''}
        ${accts.length ? `<div class="table-wrap"><table><thead><tr><th>Account</th><th>ID</th><th>Currency</th><th>Status</th><th>AI access</th></tr></thead><tbody>
          ${accts.map((a) => { const id = String(a.id).replace(/^act_/, '').replace(/\D/g, ''); const on = enabled ? enabled.includes(id) : null; return `<tr><td>${esc(a.name)}${a.business ? `<div class="small faint">${esc(a.business)}</div>` : ''}</td><td class="mono small muted">${esc(a.id)}</td><td>${esc(a.currency ?? '—')}</td><td class="small">${esc(String(a.status ?? '').toLowerCase())}</td><td>${on === null ? '<span class="small faint">default</span>' : on ? '<span class="badge ok">on</span>' : '<span class="badge plain">off</span>'}</td></tr>`; }).join('')}
        </tbody></table></div>` : '<p class="small muted">No ad accounts shared.</p>'}
        ${c.scopes ? `<p class="small faint" style="margin-top:10px">Scopes: <span class="mono">${esc(c.scopes)}</span></p>` : ''}
      </div></div>`;
  };
  return `
  <p class="small" style="margin:-4px 0 12px"><a href="/admin/users">${icon('arrow', 12)} All users</a></p>
  ${u.suspended_at ? `<div class="flash err" style="margin:0 0 14px">${icon('alert')}<span>Suspended ${fmtDateTime(u.suspended_at)}${u.suspended_reason ? `: ${esc(u.suspended_reason)}` : ''}. They can't log in and their AI apps are blocked.</span></div>` : ''}
  <div class="kpis small-kpis">
    ${kpi('Plan', esc(d.plan.name), d.comp ? `free plan${d.comp.current_period_end ? ` until ${fmtDate(d.comp.current_period_end)}` : ', no end date'}` : sub ? `${esc(sub.status)}${sub.current_period_end ? ` · ${sub.cancel_at_period_end ? 'ends' : 'renews'} ${fmtDate(sub.current_period_end)}` : ''}` : 'no subscription')}
    ${kpi('Calls this month', `${n(d.totals.month)} / ${n(d.plan.calls)}`, `${usedPct}% of plan`, usedPct >= 80 ? 'warn' : '')}
    ${kpi('All-time calls', n(d.totals.total), `${n(d.totals.errors30)} errors in 30 days`)}
    ${kpi('Platforms', d.connections.length ? d.connections.map((c: any) => (c.platform === 'meta' ? 'Meta' : 'Google')).join(' + ') : 'None')}
    ${kpi('Joined', fmtDate(u.created_at), u.is_admin ? 'admin' : '')}
  </div>
  <div class="dash">
    <div class="col">
      <div class="card"><div class="card-head"><h2>Calls per day</h2><a class="small" href="/admin/calls?q=${encodeURIComponent(u.email)}">All calls by this user</a></div>
        <div class="card-body">${stackedBars(d.daily as any, [['success', 'Success', 's-ok'], ['error', 'Error', 's-err'], ['blocked', 'Blocked', 's-warn']], 100)}</div></div>
      ${d.connections.map(conn).join('') || '<div class="card card-pad"><p class="muted">No platform connected yet.</p></div>'}
      <div class="card"><div class="card-head"><h2>Recent calls</h2></div><div class="table-wrap"><table>
        <thead><tr><th>When</th><th>Tool</th><th>Status</th><th>Time</th></tr></thead><tbody>
        ${d.recent.map((r) => `<tr><td class="small muted">${timeAgo(r.created_at)}</td><td class="ell"><a href="/admin/calls/${esc(r.id)}"><code>${esc(r.tool_name)}</code></a>${r.error_message ? `<div class="small faint ell">${esc(r.error_message)}</div>` : ''}</td><td>${statusBadge(r.status)}</td><td class="small muted tnum">${r.duration_ms ?? '—'} ms</td></tr>`).join('') || '<tr><td colspan="4" class="empty">No calls yet</td></tr>'}
        </tbody></table></div></div>
    </div>
    <aside class="col">
      <div class="card"><div class="card-head"><h2>Admin actions</h2></div><div class="card-body act-body">
        <div class="act-group"><b>Free plan</b>
          ${d.comp ? `<p class="small muted">${esc(PLANS[d.comp.plan as PlanId]?.name ?? d.comp.plan)} for free${d.comp.current_period_end ? ` until ${fmtDate(d.comp.current_period_end)}` : ', no end date'}.</p>
            ${actionForm(u.id, 'remove_comp', 'Remove free plan', { confirm: `Remove the free plan from ${u.email}? They go back to their paid plan or Free.` })}` : ''}
          <form method="post" action="/admin/users/${esc(u.id)}/actions" class="act-grid">
            <input type="hidden" name="action" value="comp_plan">
            <select class="input" name="plan" aria-label="Plan to grant"><option value="pro">Pro</option><option value="starter">Starter</option><option value="agency">Agency</option></select>
            <select class="input" name="months" aria-label="How long"><option value="1">1 month</option><option value="3">3 months</option><option value="6">6 months</option><option value="12">12 months</option><option value="forever">No end date</option></select>
            <input class="input" name="reason" placeholder="Reason (optional)" aria-label="Reason" style="grid-column:1/-1">
            <button class="btn btn-sm" style="grid-column:1/-1">${d.comp ? 'Replace free plan' : 'Grant free plan'}</button>
          </form>
          <p class="small faint">Doesn't charge or touch Paddle. Ends automatically.</p></div>
        ${targetIsSuper ? `<p class="small" style="margin-bottom:10px"><span class="badge ok">super admin</span> <span class="faint">Managed in ADMIN_EMAILS.</span></p>` : ''}
        <div class="act-group"><b>Access</b><div class="actions">
          ${self ? '<p class="small faint">Use your own dashboard for your account.</p>' : locked ? '<p class="small faint">Super admins can only be changed through ADMIN_EMAILS.</p>' : `
          ${actionForm(u.id, 'sign_out', 'Sign out everywhere', { confirm: `Sign ${u.email} out of every browser?` })}
          ${actionForm(u.id, 'revoke_ai_access', 'Revoke all AI access', { cls: 'btn-danger', confirm: `Revoke every OAuth app and private link for ${u.email}? Their AI assistants stop working until they reconnect.` })}`}
        </div></div>
        <div class="act-group"><b>Role</b><div class="actions">
          ${targetIsSuper ? '<p class="small faint">Super admin.</p>'
            : !viewer.isSuper ? `<p class="small faint">${u.is_admin ? 'Admin. ' : ''}Only a super admin can change roles.</p>`
            : u.is_admin ? actionForm(u.id, 'remove_admin', 'Remove admin', { confirm: `Remove admin rights from ${u.email}?` })
            : actionForm(u.id, 'make_admin', 'Make admin', { confirm: `Give ${u.email} full admin access, including these actions?` })}
        </div></div>
        ${self || locked ? '' : `<div class="act-group danger-zone"><b>Danger zone</b>
          ${u.suspended_at
            ? actionForm(u.id, 'unsuspend', 'Lift suspension', { cls: '', confirm: `Let ${u.email} use venxr again?` })
            : `<form method="post" action="/admin/users/${esc(u.id)}/actions" class="act-inline" onsubmit="return confirm(${esc(JSON.stringify(`Suspend ${u.email}? They are logged out and their AI apps stop working until you lift it.`))})">
                <input type="hidden" name="action" value="suspend"><input class="input" name="reason" placeholder="Reason (required)" aria-label="Suspension reason" required>
                <button class="btn btn-sm btn-danger">Suspend</button></form>`}
          ${viewer.isSuper ? `<form method="post" action="/admin/users/${esc(u.id)}/actions" class="act-inline">
            <input type="hidden" name="action" value="delete_user"><input class="input" name="confirm" placeholder="Type ${esc(u.email)} to delete" aria-label="Type the email to confirm deletion" autocomplete="off" required>
            <button class="btn btn-sm btn-danger">Delete</button></form>
          <p class="small faint">Deleting removes the account, connections, links and call log for good.</p>` : '<p class="small faint">Only a super admin can delete accounts.</p>'}</div>`}
      </div></div>
      <div class="card"><div class="card-head"><h2>Top tools</h2><span class="small faint">30 days</span></div><div class="card-body">
        ${d.tools.map((t) => hbar(`<code>${esc(t.tool_name)}</code>`, t.calls, toolMax, t.errors ? ` <span class="faint">· ${t.errors} err</span>` : '')).join('') || '<p class="small muted">No calls.</p>'}</div></div>
      <div class="card"><div class="card-head"><h2>AI clients</h2></div><div class="card-body">
        ${d.clients.map((c) => hbar(esc(c.client), c.calls, clientMax)).join('') || '<p class="small muted">No calls.</p>'}</div></div>
      <div class="card"><div class="card-head"><h2>Ad accounts used</h2></div><div class="card-body">
        ${d.accounts.map((a) => `<div class="row-item"><span class="mono small">${esc(a.account_id)}</span><span class="small muted">${a.platform === 'google' ? 'Google' : a.platform === 'dv360' ? 'DV360' : 'Meta'} · ${n(a.calls)}</span></div>`).join('') || '<p class="small muted">No account-specific calls.</p>'}</div></div>
      <div class="card"><div class="card-head"><h2>Access</h2></div><div class="card-body">
        <b class="small">OAuth apps</b>
        ${d.apps.map((a) => `<div class="row-item"><span class="small">${esc(a.client_name ?? 'MCP client')} ${a.active ? '' : '<span class="badge plain">revoked</span>'}<span class="faint"> · ${a.last_used_at ? timeAgo(a.last_used_at) : 'never used'}</span></span>${a.active && !locked ? actionForm(u.id, 'revoke_app', 'Revoke', { fields: `<input type="hidden" name="client_id" value="${esc(a.client_id)}">`, cls: 'btn-danger', confirm: `Revoke ${a.client_name ?? 'this app'} for ${u.email}?` }) : ''}</div>`).join('') || '<p class="small faint">None</p>'}
        <b class="small" style="display:block;margin-top:10px">Private links</b>
        ${d.links.map((l) => `<div class="row-item"><span class="small">${l.revoked_at ? 'revoked' : 'active'} · created ${fmtDate(l.created_at)}</span><span class="small faint">${l.last_used_at ? `used ${timeAgo(l.last_used_at)}` : 'never used'}</span></div>`).join('') || '<p class="small faint">None</p>'}
      </div></div>
      <div class="card"><div class="card-head"><h2>Billing</h2><a class="small" href="/admin/billing">All billing</a></div><div class="card-body">
        ${d.subs.map((s: any) => `<div class="row-item"><span class="small">${planBadge(s.plan, s.status)} ${esc(s.billing_interval)}</span><span class="small faint mono">${esc(s.provider_subscription_id)}</span></div>`).join('') || '<p class="small faint">Never subscribed</p>'}
        ${d.events.length ? `<b class="small" style="display:block;margin-top:10px">Webhook events</b>${d.events.map((e) => `<div class="row-item"><span class="small mono">${esc(e.event_type)}</span><span class="small ${e.error ? '' : 'faint'}">${e.error ? 'failed' : timeAgo(e.received_at)}</span></div>`).join('')}` : ''}
      </div></div>
      <div class="card"><div class="card-head"><h2>Admin history</h2></div><div class="card-body" style="padding-top:6px">
        ${audit.map((a) => `<div class="row-item" style="align-items:flex-start"><span class="small">${describe(a)}<div class="faint">by ${esc(a.admin_email)}</div></span><span class="small faint" style="white-space:nowrap">${timeAgo(a.created_at)}</span></div>`).join('') || '<p class="small faint">No admin actions on this user yet.</p>'}
      </div></div>
    </aside>
  </div>`;
}

// ============================================================================
// Connections
// ============================================================================
export function adminConnectionsPage(rows: Awaited<ReturnType<typeof import('./admin.js').adminConnections>>, f: { platform?: string; status?: string }) {
  const opt = (v: string, label: string, cur?: string) => `<option value="${v}" ${cur === v ? 'selected' : ''}>${label}</option>`;
  const shown = rows.filter((r) => (!f.platform || r.platform === f.platform) && (!f.status || (f.status === 'expiring' ? r.token_expires_at && new Date(r.token_expires_at).getTime() - Date.now() < 7 * 864e5 : r.status === f.status)));
  const meta = rows.filter((r) => r.platform === 'meta');
  const google = rows.filter((r) => r.platform === 'google');
  const accounts = rows.reduce((s, r) => s + r.accounts, 0);
  return `
  <div class="kpis small-kpis">
    ${kpi('Meta connections', n(meta.length), `${n(meta.filter((r) => r.status !== 'active').length)} need reconnect`)}
    ${kpi('Google connections', n(google.length), `${n(google.filter((r) => r.status !== 'active').length)} need reconnect`)}
    ${kpi('Ad accounts shared', n(accounts), 'across all connections')}
    ${kpi('Expiring in 7 days', n(rows.filter((r) => r.token_expires_at && new Date(r.token_expires_at).getTime() - Date.now() < 7 * 864e5 && new Date(r.token_expires_at).getTime() > Date.now()).length), 'Meta tokens last ~60 days')}
  </div>
  <div class="card">
    <div class="card-head"><form class="filters" method="get" action="/admin/connections">
      <select class="input" name="platform" aria-label="Platform">${opt('', 'All platforms', f.platform)}${opt('meta', 'Meta', f.platform)}${opt('google', 'Google Ads', f.platform)}${opt('dv360', 'DV360', f.platform)}</select>
      <select class="input" name="status" aria-label="Status">${opt('', 'Any status', f.status)}${opt('active', 'Active', f.status)}${opt('needs_reconnect', 'Needs reconnect', f.status)}${opt('expiring', 'Expiring soon', f.status)}</select>
      <button class="btn btn-sm">Apply</button></form><span class="small muted">${n(shown.length)} connections</span></div>
    <div class="table-wrap"><table class="admin-table">
      <thead><tr><th>User</th><th>Platform</th><th>Signed in as</th><th>Ad accounts</th><th>Token</th><th>Last error</th><th>Updated</th></tr></thead><tbody>
      ${shown.map((r) => { const days = r.token_expires_at ? Math.floor((new Date(r.token_expires_at).getTime() - Date.now()) / 864e5) : null; return `<tr>
        <td class="ell">${userLink(r.user_id, r.email)}</td><td>${platformBadge(r.platform, r.status)}</td>
        <td class="small">${esc(r.external_account_name ?? '—')}</td>
        <td class="tnum">${n(r.accounts)}${r.enabled !== null ? ` <span class="small faint">· ${r.enabled} on</span>` : ''}</td>
        <td class="small ${days !== null && days < 7 ? '' : 'muted'}">${days === null ? 'refreshes' : days < 0 ? '<b style="color:var(--danger)">expired</b>' : `${days} days left`}</td>
        <td class="small faint ell" style="max-width:260px">${esc(r.last_error ?? '')}</td>
        <td class="small muted">${timeAgo(r.updated_at)}</td></tr>`; }).join('') || '<tr><td colspan="7" class="empty">No connections</td></tr>'}
      </tbody></table></div>
  </div>`;
}

// ============================================================================
// Usage
// ============================================================================
export function adminUsagePage(d: Awaited<ReturnType<typeof import('./admin.js').adminUsage>>, days: number) {
  const total = d.statuses.reduce((s, x) => s + x.calls, 0);
  const st = (k: string) => d.statuses.find((x) => x.status === k)?.calls ?? 0;
  const hourMax = Math.max(1, ...d.hours.map((h) => h.calls));
  const clientMax = Math.max(1, ...d.clients.map((c) => c.calls));
  const platMax = Math.max(1, ...d.platforms.map((p) => p.calls));
  return `
  <div class="filters" style="margin-bottom:12px">${[7, 30, 90].map((x) => `<a class="btn btn-sm ${x === days ? '' : 'btn-ghost'}" href="/admin/usage?days=${x}">${x} days</a>`).join('')}</div>
  <div class="kpis small-kpis">
    ${kpi('Calls', n(total))}${kpi('Success', pct(st('success'), total))}${kpi('Errors', n(st('error')))}${kpi('Blocked by limits', n(st('blocked')))}
  </div>
  <div class="admin-grid three">
    <div class="card"><div class="card-head"><h2>By platform</h2></div><div class="card-body">
      ${d.platforms.map((p) => hbar(p.platform === 'meta' ? 'Meta' : p.platform === 'google' ? 'Google Ads' : p.platform === 'dv360' ? 'DV360' : esc(p.platform), p.calls, platMax, ` <span class="faint">· ${p.users} users</span>`)).join('') || '<p class="small muted">No calls.</p>'}</div></div>
    <div class="card"><div class="card-head"><h2>By AI client</h2></div><div class="card-body">
      ${d.clients.slice(0, 8).map((c) => hbar(esc(c.client), c.calls, clientMax, ` <span class="faint">· ${pct(c.oauth, c.calls)} OAuth</span>`)).join('') || '<p class="small muted">No calls.</p>'}</div></div>
    <div class="card"><div class="card-head"><h2>By hour (UTC)</h2></div><div class="card-body">
      <div class="hours">${d.hours.map((h) => `<div title="${h.hour}:00 UTC · ${h.calls} calls" style="height:${Math.max(3, (h.calls / hourMax) * 100)}%" class="${h.calls ? '' : 'zero'}"></div>`).join('')}</div>
      <div class="chart-axis"><span>00</span><span>06</span><span>12</span><span>18</span><span>23</span></div></div></div>
  </div>
  <div class="card"><div class="card-head"><h2>Tools</h2><a class="small" href="/admin/calls">Browse all calls</a></div><div class="table-wrap"><table class="admin-table">
    <thead><tr><th>Tool</th><th>Platform</th><th>Calls</th><th>Users</th><th>Errors</th><th>Error rate</th><th>Blocked</th><th>Avg ms</th><th>p95 ms</th></tr></thead><tbody>
    ${d.tools.map((t) => `<tr><td class="ell"><a href="/admin/calls?tool=${encodeURIComponent(t.tool_name)}"><code>${esc(t.tool_name)}</code></a></td><td class="small">${t.platform === 'google' ? 'Google' : t.platform === 'dv360' ? 'DV360' : t.platform === 'meta' ? 'Meta' : '—'}</td>
      <td class="tnum">${n(t.calls)}</td><td class="tnum">${n(t.users)}</td><td class="tnum">${n(t.errors)}</td>
      <td class="tnum ${t.errors / Math.max(1, t.calls) > 0.1 ? '' : 'faint'}">${pct(t.errors, t.calls)}</td><td class="tnum">${n(t.blocked)}</td><td class="tnum small muted">${n(t.avg_ms)}</td><td class="tnum small muted">${t.p95 ?? '—'}</td></tr>`).join('') || '<tr><td colspan="9" class="empty">No calls</td></tr>'}
    </tbody></table></div></div>`;
}

// ============================================================================
// Billing
// ============================================================================
export function adminBillingPage(d: Awaited<ReturnType<typeof import('./admin.js').adminBilling>>) {
  return `
  <div class="kpis small-kpis">
    ${kpi('MRR', usd(d.mrr), `ARR ${usd(d.mrr * 12)}`)}
    ${kpi('Active subscriptions', n(d.live), `${n(d.comped)} free (comp) plans, not in MRR`)}
    ${kpi('New (30d)', n(d.churn.new30))}
    ${kpi('Cancelled (30d)', n(d.churn.canceled30), '', d.churn.canceled30 ? 'warn' : '')}
    ${kpi('Payment failed', n(d.subs.filter((s) => s.status === 'past_due').length), '', d.subs.some((s) => s.status === 'past_due') ? 'warn' : '')}
  </div>
  <div class="admin-grid">
    <div class="card"><div class="card-head"><h2>Revenue by plan</h2></div><div class="table-wrap"><table>
      <thead><tr><th>Plan</th><th>Subscriptions</th><th>MRR</th></tr></thead><tbody>
      ${(['starter', 'pro', 'agency'] as PlanId[]).map((p) => `<tr><td>${PLANS[p].name}</td><td class="tnum">${n(d.byPlan[p]?.subs ?? 0)}</td><td class="tnum">${usd(d.byPlan[p]?.mrr ?? 0)}</td></tr>`).join('')}
      </tbody></table></div></div>
    <div class="card"><div class="card-head"><h2>Webhook events</h2><span class="small faint">latest 40</span></div><div class="table-wrap"><table>
      <thead><tr><th>Event</th><th>User</th><th>Result</th><th>When</th></tr></thead><tbody>
      ${d.events.map((e) => `<tr><td class="mono small">${esc(e.event_type)}</td><td class="small ell">${esc(e.email ?? '—')}</td><td>${e.error ? `<span class="badge danger" title="${esc(e.error)}">failed</span>` : e.processed ? '<span class="badge ok">ok</span>' : '<span class="badge plain">stored</span>'}</td><td class="small muted">${timeAgo(e.received_at)}</td></tr>`).join('') || '<tr><td colspan="4" class="empty">No webhooks received yet</td></tr>'}
      </tbody></table></div></div>
  </div>
  <div class="card"><div class="card-head"><h2>Subscriptions</h2></div><div class="table-wrap"><table class="admin-table">
    <thead><tr><th>User</th><th>Plan</th><th>Interval</th><th>Status</th><th>Period ends</th><th>Paddle subscription</th><th>Started</th></tr></thead><tbody>
    ${d.subs.map((s) => `<tr><td class="ell">${userLink(s.user_id, s.email)}</td><td>${planBadge(s.plan, s.status)}</td><td class="small">${s.billing_interval === 'year' ? 'Yearly' : 'Monthly'}</td>
      <td class="small">${s.provider === 'manual' ? '<span class="badge plain">free</span> ' : ''}${esc(s.status)}${s.cancel_at_period_end && s.status !== 'canceled' ? ' · cancels at period end' : ''}</td><td class="small muted">${fmtDate(s.current_period_end)}</td>
      <td class="mono small muted">${esc(s.provider_subscription_id)}</td><td class="small muted">${fmtDate(s.created_at)}</td></tr>`).join('') || '<tr><td colspan="7" class="empty">No subscriptions yet</td></tr>'}
    </tbody></table></div></div>`;
}

// ============================================================================
// AI apps
// ============================================================================
export function adminAppsPage(rows: Awaited<ReturnType<typeof import('./admin.js').adminApps>>) {
  return `
  <p class="small muted" style="margin-bottom:12px">Every MCP client that registered through OAuth (dynamic client registration). One AI product can register several times, for example once per device.</p>
  <div class="card"><div class="table-wrap"><table class="admin-table">
    <thead><tr><th>Client</th><th>Redirect</th><th>Users</th><th>Live tokens</th><th>Calls 30d</th><th>Last used</th><th>Registered</th></tr></thead><tbody>
    ${rows.map((r) => { let host = '—'; try { host = r.redirect ? new URL(r.redirect).host : '—'; } catch { /* custom scheme */ host = r.redirect ?? '—'; } return `<tr><td><b>${esc(r.client_name ?? 'Unnamed client')}</b><div class="small faint mono">${esc(r.client_id.slice(0, 8))}…</div></td>
      <td class="small mono">${esc(host)}</td><td class="tnum">${n(r.users)}</td><td class="tnum">${n(r.active_tokens)}</td><td class="tnum">${n(r.calls30)}</td>
      <td class="small muted">${r.last_used ? timeAgo(r.last_used) : 'never'}</td><td class="small muted">${fmtDate(r.created_at)}</td></tr>`; }).join('') || '<tr><td colspan="7" class="empty">No AI apps have connected with OAuth yet</td></tr>'}
    </tbody></table></div></div>`;
}

// ============================================================================
// System
// ============================================================================
export function adminSystemPage(
  d: Awaited<ReturnType<typeof import('./admin.js').adminSystem>>,
  audit: { admin_email: string; target_email: string | null; target_user_id: string | null; action: AdminAction; details: any; created_at: Date }[],
) {
  return `
  <div class="admin-grid">
    <div class="card"><div class="card-head"><h2>Health checks</h2><span class="small faint">checked ${fmtDateTime(d.db.now)}</span></div><div class="card-body" style="padding-top:6px">
      ${d.checks.map((c) => `<div class="row-item"><span>${c.ok ? `<span style="color:var(--ok)">${icon('check', 14)}</span>` : `<span style="color:var(--danger)">${icon('alert', 14)}</span>`} ${esc(c.name)}</span><span class="small ${c.ok ? 'muted' : ''}" style="text-align:right">${esc(c.detail)}</span></div>`).join('')}
    </div></div>
    <div class="card"><div class="card-head"><h2>Database</h2><span class="small faint">${esc(d.db.size)}</span></div><div class="table-wrap"><table>
      <thead><tr><th>Table</th><th>Rows (approx.)</th></tr></thead><tbody>
      ${d.tables.map((t) => `<tr><td class="mono small">${esc(t.table)}</td><td class="tnum">${n(t.rows)}</td></tr>`).join('')}
      </tbody></table></div>
      <div class="card-body small faint" style="border-top:1px solid var(--border)">Migrations applied: ${d.migrations.map((m) => `<span class="mono">${esc(m.name)}</span>`).join(', ')}</div></div>
  </div>
  <div class="card"><div class="card-head"><h2>Admin audit log</h2><span class="small faint">every admin action, latest 100</span></div><div class="table-wrap"><table class="admin-table">
    <thead><tr><th>When</th><th>Admin</th><th>User</th><th>Action</th></tr></thead><tbody>
    ${audit.map((a) => `<tr><td class="small muted" title="${esc(fmtDateTime(a.created_at))}">${timeAgo(a.created_at)}</td><td class="small">${esc(a.admin_email)}</td>
      <td class="small ell">${a.target_user_id ? userLink(a.target_user_id, a.target_email ?? '—') : `${esc(a.target_email ?? '—')} <span class="faint">(deleted)</span>`}</td><td class="small">${describe(a)}</td></tr>`).join('') || '<tr><td colspan="4" class="empty">No admin actions yet</td></tr>'}
    </tbody></table></div></div>`;
}
