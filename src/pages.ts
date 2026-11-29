import { config } from './config.js';
import { type Interval, type Plan, type PlanId, PLANS, PAID_PLANS } from './plans.js';
import { LOGO, esc, icon } from './views.js';
import { type Brand, brand } from './brandIcons.js';
import { DEMO_JS, demoHtml } from './demo.js';

/** Public website: landing, pricing, docs, security, legal pages and the OAuth consent screen. */

const BRAND = config.company.name;
const SUPPORT = config.company.supportEmail;
const PROCESSOR = esc(config.company.paymentProcessor);
/** Dodo one-time mode: plans are bought for a period and never renew. */
const ONE_TIME = config.billingProvider === 'dodo' && Boolean(config.dodo.oneTimeProductId);
/** The public server URL (production domain), shown on the website, docs and demo. */
const mcpUrl = () => `${config.publicUrl}/mcp`;
const usd = (n: number) => `$${n.toLocaleString('en-US')}`;

// ============================================================================
// Landing page
// ============================================================================
export function homePage(p: { metaTools: number; googleTools: number; google: boolean }) {
  const total = p.metaTools + (p.google ? p.googleTools : 0) || 170;
  const platforms = p.google ? 'Meta and Google Ads' : 'Meta Ads';
  const server = esc(mcpUrl());
  const logo = (b: Brand, size = 16) => `<span class="logo-chip">${brand(b, size)}</span>`;

  const demo = demoHtml({ total, google: p.google });

  // ---------- bento ----------
  const spark = `<svg class="spark" viewBox="0 0 320 84" role="img" aria-label="Example: daily CPA rising from $18 to $41 over 14 days">
    <path class="base" d="M0 58H320"/><text x="4" y="54">target $20</text>
    <path class="area" d="M0 62 L25 60 L50 63 L75 59 L100 61 L125 58 L150 60 L175 55 L200 50 L225 44 L250 36 L275 30 L300 22 L320 18 L320 84 L0 84Z"/>
    <path class="line" d="M0 62 L25 60 L50 63 L75 59 L100 61 L125 58 L150 60 L175 55 L200 50 L225 44 L250 36 L275 30 L300 22 L320 18"/>
    <circle class="dot" cx="320" cy="18" r="4"/><text x="252" y="12">CPA $41</text></svg>`;

  const bento = `
  <div class="bento">
    <div class="tile span-3"><span class="kicker">Build</span><h3>Turns a brief into campaigns</h3>
      <p>Describe the offer, budget and audience. Your AI creates the campaign, ad sets and ads, paused, and waits for your go-ahead.</p>
      <div class="art mini-chat">
        <div class="u">Launch a $60/day conversions campaign for the winter sale. Keep it paused.</div>
        <div class="t">meta_create_campaign · meta_create_adset · meta_create_ad</div>
        <div class="a"><b>Campaign built</b>: 1 campaign, 3 ad sets, 6 ads. Status <b>PAUSED</b>. Ready for review.</div>
      </div></div>
    <div class="tile span-3"><span class="kicker">Where you work</span><h3>Lives inside your AI assistant</h3>
      <p>No new dashboard to learn. Ask in Claude, ChatGPT or your editor, with the same account access everywhere.</p>
      <div class="art"><div class="chips">
        ${([['claude', 'Claude'], ['openai', 'ChatGPT'], ['claudecode', 'Claude Code'], ['cursor', 'Cursor'], ['gemini', 'Gemini CLI'], ['n8n', 'n8n']] as [Brand, string][]).map(([b, c]) => `<span>${brand(b, 14)}${c}</span>`).join('')}<span>Any MCP client</span>
      </div></div></div>
    <div class="tile span-2"><span class="kicker">Monitor</span><h3>Catches problems early</h3>
      <p>Pacing, rising CPA, ad fatigue and broken tracking, spotted across every account you manage.</p>
      <div class="art">${spark}</div></div>
    <div class="tile span-2"><span class="kicker">Trace</span><h3>Every call on the record</h3>
      <p>Each tool call is logged with its account, arguments, result and the exact API requests it made.</p>
      <div class="art log">
        <div><span class="faint">09:14</span><span class="tn">meta_get_insights</span><span class="badge ok">ok</span></div>
        <div><span class="faint">09:16</span><span class="tn">meta_update_adset</span><span class="badge ok">ok</span></div>
        <div><span class="faint">09:21</span><span class="tn">google_ads_get_campaigns</span><span class="badge blocked">blocked</span></div>
      </div></div>
    <div class="tile span-2"><span class="kicker">Control</span><h3>You approve what goes live</h3>
      <p>Write tools are flagged, new campaigns start paused, and the AI only touches accounts you enable.</p>
      <div class="art"><div class="approve" style="font-size:12.5px"><span>Raise budget to <b>$120/day</b>?</span><span class="btns"><span class="btn btn-sm">Approve</span></span></div></div></div>
  </div>`;

  // ---------- quickstart ----------
  const QS_LOGO: Record<string, Brand> = { claude: 'claude', chatgpt: 'openai', code: 'claudecode', cursor: 'cursor', n8n: 'n8n' };
  const qs: [string, string, string, [string, string][]][] = [
    ['claude', 'Claude', `Connect ${esc(BRAND)} to Claude`, [
      ['Add a custom connector', 'Settings › Connectors › Add custom connector. Paste the server URL below.'],
      ['Sign in and approve', `Click Connect, log in to ${esc(BRAND)} and allow access.`],
      ['Turn it on in a chat', 'Enable the connector from the tools menu, then ask your first question.'],
    ]],
    ['chatgpt', 'ChatGPT', `Connect ${esc(BRAND)} to ChatGPT`, [
      ['Turn on developer mode', 'Settings › Apps & Connectors › Advanced settings.'],
      ['Create the connector', 'Click Create, paste the server URL below and choose OAuth.'],
      ['Approve and chat', `Log in to ${esc(BRAND)}, allow access, then pick it in a new chat.`],
    ]],
    ['code', 'Claude Code', `Connect ${esc(BRAND)} to Claude Code`, [
      ['Add the server', `Run <code>claude mcp add --transport http ${esc(BRAND.toLowerCase())}-ads ${server}</code>`],
      ['Authenticate', 'Type <code>/mcp</code>, pick the server and choose Authenticate.'],
      ['Ask in your terminal', 'Reports, audits and bulk edits right next to your code.'],
    ]],
    ['cursor', 'Cursor', `Connect ${esc(BRAND)} to Cursor`, [
      ['Copy your private link', 'Dashboard › Connect your AI › Private link.'],
      ['Add it to mcp.json', 'Settings › MCP › Add server, or edit <code>.cursor/mcp.json</code>.'],
      ['Use it in agent mode', 'The tools appear in Cursor’s agent automatically.'],
    ]],
    ['n8n', 'n8n / API', `Use ${esc(BRAND)} from n8n or your code`, [
      ['Copy your API token', 'Your private link’s secret starts with <code>vxr_</code>.'],
      ['Call the server', `POST JSON-RPC to <code>${server}</code> with <code>Authorization: Bearer vxr_…</code>`],
      ['Automate', 'Schedule reports, alerts and budget rules on top of the same tools.'],
    ]],
  ];
  const quickstart = `
  <div class="qs" data-qs>
    <div class="qs-tabs" role="tablist">${qs.map(([id, label], i) => `<button role="tab" aria-selected="${i === 0}" aria-controls="qs-${id}">${brand(QS_LOGO[id]!, 15)}${label}</button>`).join('')}</div>
    ${qs
      .map(
        ([id, , title, steps], i) => `<div class="card qs-card" role="tabpanel" id="qs-${id}" ${i ? 'hidden' : ''}>
      <span class="kicker">Quickstart</span><h3>${title}</h3>
      <ol class="qs-steps">${steps.map(([t, d], n) => `<li><span class="n">${n + 1}</span><div><b>${t}</b><span>${d}</span></div></li>`).join('')}</ol>
      <div class="try"><span class="lbl">Server URL</span><code>${server}</code><button class="btn btn-ghost btn-sm" type="button" data-copy="${server}">${icon('copy', 13)}<span class="label">Copy</span></button></div>
      <div class="try" style="margin-top:10px"><span class="lbl">Try</span><code>List my ad accounts and yesterday's spend for each</code></div>
    </div>`,
      )
      .join('')}
    <p class="small muted" style="text-align:center;margin-top:16px"><a href="/docs">All setup guides ${icon('arrow', 13)}</a></p>
  </div>`;

  return `
<section class="hero">
  <div class="container">
    <span class="pill"><span class="new">New</span> One-click connect for Claude and ChatGPT</span>
    <h1>Run your ad accounts from <span class="warm">the AI you already use.</span></h1>
    <p class="lead">${esc(BRAND)} is the MCP server for ${platforms}. Ask questions, get answers from live data, and launch or fix campaigns from Claude, ChatGPT or Cursor. You approve every change.</p>
    <div class="cta">
      <a class="btn btn-lg" href="/signup">Start free ${icon('arrow')}</a>
      <a class="btn btn-ghost btn-lg" href="#quickstart">Connect in 2 minutes</a>
    </div>
    <div class="trust"><span>${icon('check', 14)} Free plan, no card</span><span>${icon('check', 14)} ${total} tools</span><span>${icon('check', 14)} Every call logged</span></div>
    ${demo}
  </div>
</section>

<section class="section tight">
  <div class="container">
    <p class="small faint" style="text-align:center;margin-bottom:18px">Works with the AI tools your team already uses, on the ad platforms you already pay for</p>
    <div class="strip">
      ${([['claude', 'Claude'], ['openai', 'ChatGPT'], ['claudecode', 'Claude Code'], ['cursor', 'Cursor'], ['gemini', 'Gemini CLI'], ['n8n', 'n8n']] as [Brand, string][]).map(([b, n]) => `<span class="item">${brand(b, 20)}${n}</span>`).join('')}
      <span class="faint">·</span>
      <span class="item">${brand('meta', 20)}Meta Ads</span>${p.google ? `<span class="item">${brand('googleads', 20)}Google Ads</span>` : ''}
    </div>
  </div>
</section>

<section class="section" id="product">
  <div class="container">
    <div class="section-head"><span class="pill">What ${esc(BRAND)} does</span>
      <h2>A media buyer’s toolkit, inside a chat</h2>
      <p>${total} tools covering the ${platforms} APIs: reporting, audits, targeting, creatives, budgets and bulk edits.</p></div>
    ${bento}
  </div>
</section>

<section class="section alt" id="quickstart">
  <div class="container">
    <div class="section-head"><span class="pill">Your AI workspace</span><h2>Connected in three steps</h2><p>Pick your assistant. No code, no developer tokens, nothing to host.</p></div>
    ${quickstart}
  </div>
</section>

<section class="section" id="how">
  <div class="container">
    <div class="section-head"><span class="pill">How it works</span><h2>Delegate the busywork, keep the decisions</h2></div>
    <div class="process">
      <div><span class="k">Step 1 · Connect</span><h3>Link your ad accounts</h3><p>Sign in with Facebook${p.google ? ' and Google' : ''}, then choose the ad accounts the AI may use. Business Manager and MCC client accounts work too.</p></div>
      <div><span class="k">Step 2 · Ask</span><h3>Brief it like a teammate</h3><p>“Why did CPA jump on Tuesday?” “Build a retargeting campaign.” Reads run instantly against live data.</p></div>
      <div><span class="k">Step 3 · Approve</span><h3>Review, then ship</h3><p>Changes are flagged, so your AI asks before running them. Everything it did is in your call log.</p></div>
    </div>
  </div>
</section>

<section class="section alt">
  <div class="container split">
    <div>
      <span class="pill">Call tracing</span>
      <h2>See exactly what your AI did, call by call</h2>
      <p class="muted" style="font-size:16px">Every tool call is recorded with the client that made it, the ad account, the arguments, the response, and each Graph API or Google Ads API request underneath. Filter by platform, tool or status and open any call for the full trace.</p>
      <div class="checks">
        <div>${icon('check', 15)}<span>Which assistant called, through OAuth or your private link</span></div>
        <div>${icon('check', 15)}<span>Account, tool, duration and outcome for every request</span></div>
        <div>${icon('check', 15)}<span>Upstream API calls with access tokens redacted</span></div>
        <div>${icon('check', 15)}<span>Blocked calls when a plan limit or disabled account stops them</span></div>
      </div>
    </div>
    <div class="card trace" aria-label="Example call log">
      <div class="row h"><span>Time</span><span>Tool</span><span>Status</span><span style="text-align:right">ms</span></div>
      <div class="row"><span class="num" style="text-align:left">09:14</span><span class="tool">meta_get_account_insights</span><span><span class="badge ok">success</span></span><span class="num">1184</span></div>
      <div class="row"><span class="num" style="text-align:left">09:14</span><span class="tool">google_ads_get_search_terms_report</span><span><span class="badge ok">success</span></span><span class="num">903</span></div>
      <div class="row"><span class="num" style="text-align:left">09:16</span><span class="tool">meta_update_adset</span><span><span class="badge ok">success</span></span><span class="num">640</span></div>
      <div class="row"><span class="num" style="text-align:left">09:21</span><span class="tool">google_ads_pause_campaign</span><span><span class="badge blocked">blocked</span></span><span class="num">4</span></div>
      <div class="detail"><b>POST</b> /v26.0/23851…/ status=PAUSED<br><b>GET</b> /v26.0/act_1043…/insights fields=spend,actions access_token=***redacted***</div>
    </div>
  </div>
</section>

<section class="section">
  <div class="container">
    <div class="section-head"><span class="pill">Built for real budgets</span><h2>Safe by default</h2></div>
    <div class="guarantees">
      <div><span class="icon-tile">${icon('shield', 17)}</span><h3>Changes need your OK</h3><p>Create, update, pause and remove tools are marked as changes, so your assistant asks first.</p></div>
      <div><span class="icon-tile">${icon('key', 17)}</span><h3>You choose the accounts</h3><p>The AI works only in the ad accounts you enable. Anything else is blocked and logged.</p></div>
      <div><span class="icon-tile">${icon('lock', 17)}</span><h3>Credentials stay here</h3><p>Platform tokens are encrypted with AES-256-GCM and never reach the AI client or model.</p></div>
      <div><span class="icon-tile">${icon('refresh', 17)}</span><h3>Revoke in one click</h3><p>Disconnect a platform, rotate your link or remove an app’s access instantly.</p></div>
    </div>
  </div>
</section>

<section class="section alt">
  <div class="container">
    <div class="section-head"><span class="pill">Pricing</span><h2>Start free. Upgrade when it pays for itself.</h2><p>Every plan includes all ${platforms} tools. Pay for usage and accounts, never a share of ad spend.</p></div>
    ${planCards({ interval: 'month', compact: true })}
    <p class="small muted" style="text-align:center;margin-top:22px"><a href="/pricing">Compare plans and yearly pricing ${icon('arrow', 13)}</a></p>
  </div>
</section>

<section class="section">
  <div class="container">
    <div class="section-head"><h2>Questions</h2></div>
    ${faq(FAQ_GENERAL)}
  </div>
</section>

<section class="section tight" style="padding-top:0">
  <div class="container">
    <div class="band">
      <h2>Give your AI the keys. Keep the final say.</h2>
      <p>Free plan, no credit card. Connect ${platforms} in two minutes.</p>
      <div class="cta" style="margin-top:0"><a class="btn btn-lg btn-light" href="/signup">Create your account ${icon('arrow')}</a><a class="btn btn-lg btn-ghost" href="/docs">Read the docs</a></div>
    </div>
  </div>
</section>
<script>${DEMO_JS}${QS_JS}</script>`;
}

/** Quickstart client switcher. */
const QS_JS = `
document.querySelectorAll('[data-qs]').forEach(qs => qs.addEventListener('click', (e) => {
  const t = e.target.closest('[role=tab]'); if (!t) return;
  qs.querySelectorAll('[role=tab]').forEach(b => b.setAttribute('aria-selected', String(b === t)));
  qs.querySelectorAll('[role=tabpanel]').forEach(p => p.hidden = p.id !== t.getAttribute('aria-controls'));
}));
`;

const FAQ_GENERAL: [string, string][] = [
  ['What is MCP?', 'The Model Context Protocol is the open standard AI assistants use to call external tools. Claude, ChatGPT, Cursor and many others support it, so one connection works everywhere.'],
  ['Can the AI spend my money without asking?', 'Tools that change an account are marked as changes, and Claude and ChatGPT ask for your approval before running them. New campaigns are created paused unless you say otherwise. You can also limit which ad accounts the AI may touch.'],
  ['Which ad accounts are supported?', 'Personal, Business Manager and agency client ad accounts on Meta, and Google Ads accounts including client accounts under manager (MCC) accounts.'],
  ['What counts as a tool call?', 'Each time your AI runs one of our tools, for example "get campaign insights", that is one call. A typical question uses 1 to 5 calls. Calls blocked by a limit do not count.'],
  ['Do you store my ad data?', 'We store the tool calls you make (arguments and a truncated response) so you can audit them in your call log, for the retention period of your plan. We never sell data or use it to train models.'],
  ['Can I cancel anytime?', 'Yes. Cancel from the billing page and keep your plan until the end of the period you paid for.'],
];

const faq = (items: [string, string][]) =>
  `<div class="faq">${items.map(([q, a]) => `<details><summary>${q}</summary><p>${a}</p></details>`).join('')}</div>`;

// ============================================================================
// Pricing
// ============================================================================
interface PricingCtx {
  interval: Interval;
  compact?: boolean;
  currentPlan?: PlanId | null;
  loggedIn?: boolean;
}

function planCards(ctx: PricingCtx) {
  const plans = (['free', ...PAID_PLANS] as PlanId[]).map((id) => PLANS[id]);
  return `<div class="plans" data-plans>${plans.map((pl) => planCard(pl, ctx)).join('')}</div>`;
}

function planCard(pl: Plan, ctx: PricingCtx) {
  const price = (iv: Interval) => (pl.monthly === 0 ? 0 : iv === 'year' ? Math.round(pl.yearly / 12) : pl.monthly);
  const note = (iv: Interval) =>
    pl.monthly === 0
      ? 'Free forever'
      : ONE_TIME
        ? iv === 'year' ? `${usd(pl.yearly)} once · 12 months, no auto-renewal` : 'Paid once · 1 month, no auto-renewal'
        : iv === 'year' ? `${usd(pl.yearly)} billed yearly` : 'Billed monthly';
  const current = ctx.currentPlan === pl.id;
  let cta: string;
  if (ctx.compact) cta = `<a class="btn ${pl.highlight ? '' : 'btn-ghost'} btn-block" href="${pl.id === 'free' ? '/signup' : '/pricing'}">${pl.id === 'free' ? 'Start free' : `Choose ${pl.name}`}</a>`;
  else if (current) cta = `<a class="btn btn-ghost btn-block" href="/dashboard/billing">Current plan</a>`;
  else if (pl.id === 'free') cta = `<a class="btn btn-ghost btn-block" href="${ctx.loggedIn ? '/dashboard/billing' : '/signup'}">${ctx.loggedIn ? 'Downgrade in billing' : 'Start free'}</a>`;
  else cta = `<button class="btn ${pl.highlight ? '' : 'btn-ghost'} btn-block" type="button" data-checkout="${pl.id}">${ctx.currentPlan && ctx.currentPlan !== 'free' ? `Switch to ${pl.name}` : `Start ${pl.name}`}</button>`;

  return `<div class="card plan ${pl.highlight ? 'hl' : ''}">
    ${pl.highlight ? '<span class="ribbon">Most popular</span>' : ''}
    <h3>${pl.name}</h3><p class="tl">${pl.tagline}</p>
    <div class="price"><span class="amt" data-month="${usd(price('month'))}" data-year="${usd(price('year'))}">${usd(price(ctx.interval))}</span><span class="muted">/ month</span></div>
    <div class="price-note" data-month="${note('month')}" data-year="${note('year')}">${note(ctx.interval)}</div>
    <ul>${pl.features.map((f) => `<li>${icon('check', 14)}<span>${f}</span></li>`).join('')}</ul>
    ${cta}
  </div>`;
}

export function pricingPage(p: {
  user: { id: string; email: string } | null;
  currentPlan: PlanId | null;
  billingReady: boolean;
  paddle: { env: string; clientToken: string };
  provider: 'dodo' | 'revenuecat' | 'paddle';
  prices: Record<string, string>; // "pro_month" → Paddle price id
  preselect?: string;
}) {
  const rows: [string, (pl: Plan) => string][] = [
    ['Tool calls per month', (pl) => pl.calls.toLocaleString()],
    ['Ad accounts', (pl) => String(pl.accounts)],
    ['Meta Ads tools (read + write)', () => '✓'],
    ['Google Ads tools (read + write)', () => '✓'],
    ['Claude, ChatGPT, Cursor and any MCP client', () => '✓'],
    ['OAuth connect and private API link', () => '✓'],
    ['Call log and upstream traces', (pl) => ({ free: '7 days', starter: '30 days', pro: '90 days', agency: '1 year' })[pl.id]],
    ['Support', (pl) => ({ free: 'Community', starter: 'Email', pro: 'Priority email', agency: 'Priority chat' })[pl.id]],
  ];
  const plans = (['free', ...PAID_PLANS] as PlanId[]).map((id) => PLANS[id]);
  const data = {
    loggedIn: Boolean(p.user),
    email: p.user?.email ?? null,
    userId: p.user?.id ?? null,
    ready: p.billingReady,
    provider: p.provider,
    oneTime: ONE_TIME,
    env: p.paddle.env,
    token: p.paddle.clientToken,
    prices: p.prices,
    current: p.currentPlan,
    preselect: p.preselect ?? null,
    successUrl: `${config.baseUrl}/dashboard/billing?checkout=success`,
  };
  return `
<section class="page-hero"><div class="container">
  <span class="pill">Pricing</span>
  <h1>Plans that grow with your ad accounts</h1>
  <p>Every plan includes all Meta and Google Ads tools. Pay for usage and accounts, never a percentage of ad spend.</p>
  <div style="margin-top:28px"><div class="toggle" role="group" aria-label="Billing period">
    <button type="button" data-interval="month" aria-pressed="true">Monthly</button>
    <button type="button" data-interval="year" aria-pressed="false">Yearly <span class="save">2 months free</span></button>
  </div></div>
</div></section>
<div class="container" style="padding-bottom:40px">
  ${planCards({ interval: 'month', currentPlan: p.currentPlan, loggedIn: Boolean(p.user) })}
  <div class="card enterprise">
    <div><h3 style="font-size:18px">Enterprise</h3><p class="muted small" style="margin-top:4px">Unlimited accounts, custom call volume, SSO, DPA, invoicing and a dedicated contact.</p></div>
    <a class="btn btn-ghost" href="mailto:${esc(SUPPORT)}?subject=${encodeURIComponent(`${BRAND} Enterprise`)}">Talk to us</a>
  </div>
  ${p.billingReady ? '' : `<div class="note" style="margin-top:18px">${icon('alert')}<span>Checkout isn't configured on this server yet. Plans are shown for reference.</span></div>`}

  <h2 style="font-size:30px;letter-spacing:-.03em;margin:88px 0 20px;text-align:center">Compare plans</h2>
  <div class="card table-wrap"><table class="compare">
    <thead><tr><th></th>${plans.map((pl) => `<th>${pl.name}</th>`).join('')}</tr></thead>
    <tbody>${rows.map(([label, f]) => `<tr><td>${label}</td>${plans.map((pl) => `<td>${f(pl)}</td>`).join('')}</tr>`).join('')}</tbody>
  </table></div>

  <h2 style="font-size:30px;letter-spacing:-.03em;margin:88px 0 24px;text-align:center">Billing questions</h2>
  ${faq([
    ['Who processes payments?', `${PROCESSOR}, our reseller and Merchant of Record, handles checkout, invoices and sales tax / VAT. Your card details never reach our servers.`],
    ['What happens when I hit my monthly limit?', 'Your AI gets a clear message that the limit was reached, and nothing else runs until the next month or until you upgrade. Upgrades apply immediately.'],
    ONE_TIME
      ? ['How does payment work?', 'You pay once for 1 month or 12 months of a plan. Nothing renews automatically: when the period ends you move to the Free plan until you buy again. Buying the same plan again extends it; buying a different plan switches to it right away.']
      : ['Can I change plans?', 'Yes, any time. Upgrades and downgrades are prorated automatically.'],
    ['Do you offer refunds?', 'New subscriptions can be refunded within 14 days if the service did not work for you. See our <a href="/refunds">refund policy</a>.'],
    ['Is there a free trial?', 'The Free plan is free forever with 50 calls a month, so you can try everything before paying.'],
  ])}
</div>
<script>
(() => {
  const D = ${JSON.stringify(data).replace(/</g, '\\u003c')};
  let interval = 'month';
  document.querySelectorAll('[data-interval]').forEach(b => b.addEventListener('click', () => {
    interval = b.dataset.interval;
    document.querySelectorAll('[data-interval]').forEach(x => x.setAttribute('aria-pressed', String(x === b)));
    document.querySelectorAll('[data-month]').forEach(el => el.textContent = el.dataset[interval]);
  }));
  let paddleReady = false;
  function initPaddle() {
    if (paddleReady || !D.ready || !window.Paddle) return paddleReady;
    if (D.env !== 'production') Paddle.Environment.set('sandbox');
    Paddle.Initialize({ token: D.token, eventCallback: (e) => { if (e.name === 'checkout.completed') setTimeout(() => location.href = D.successUrl, 1500); } });
    return (paddleReady = true);
  }
  async function checkout(plan) {
    if (!D.loggedIn) { location.href = '/signup?next=' + encodeURIComponent('/pricing?plan=' + plan + '&interval=' + interval); return; }
    if (!D.ready) { alert('Checkout is not configured yet. Please contact support.'); return; }
    if (D.oneTime || ((D.provider === 'revenuecat' || D.provider === 'dodo') && (!D.current || D.current === 'free'))) {
      location.href = '/billing/checkout?plan=' + encodeURIComponent(plan) + '&interval=' + interval; return;
    }
    if (D.current && D.current !== 'free') {
      const f = document.createElement('form'); f.method = 'post'; f.action = '/billing/change';
      f.innerHTML = '<input name="plan" value="' + plan + '"><input name="interval" value="' + interval + '">';
      document.body.appendChild(f); f.submit(); return;
    }
    if (!initPaddle()) { alert('Payment form is still loading, try again in a second.'); return; }
    Paddle.Checkout.open({
      items: [{ priceId: D.prices[plan + '_' + interval], quantity: 1 }],
      customer: { email: D.email },
      customData: { user_id: D.userId },
      settings: { displayMode: 'overlay', theme: matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light', successUrl: D.successUrl },
    });
  }
  document.addEventListener('click', (e) => { const b = e.target.closest('[data-checkout]'); if (b) checkout(b.dataset.checkout); });
  const qs = new URLSearchParams(location.search);
  if (qs.get('interval') === 'year') document.querySelector('[data-interval=year]').click();
  if (D.preselect && D.loggedIn) window.addEventListener('load', () => setTimeout(() => checkout(D.preselect), 400));
})();
</script>`;
}

export const paddleHead = () => `<script src="https://cdn.paddle.com/paddle/v2/paddle.js"></script>`;

// ============================================================================
// Docs
// ============================================================================
export function docsPage(p: { metaTools: string[]; googleTools: string[]; google: boolean }) {
  const url = esc(mcpUrl());
  const sections: [string, string][] = [
    ['quick-start', 'Quick start'],
    ['claude', 'Claude'],
    ['chatgpt', 'ChatGPT'],
    ['claude-code', 'Claude Code'],
    ['cursor', 'Cursor and VS Code'],
    ['gemini', 'Gemini CLI'],
    ['api', 'n8n and API'],
    ['tools', 'Tool list'],
    ['limits', 'Limits and errors'],
    ['tracing', 'Call log and tracing'],
  ];
  const toolList = (names: string[]) =>
    names.length ? `<div class="tool-grid">${names.map((n) => `<code>${esc(n)}</code>`).join('')}</div>` : '<p>The tool list loads when the tools service is running.</p>';
  return `<div class="container doc">
  <nav class="doc-nav"><span class="h">On this page</span>${sections.map(([id, t]) => `<a href="#${id}">${t}</a>`).join('')}</nav>
  <article class="prose">
    <h1>Setup guides</h1>
    <p>${esc(BRAND)} is a hosted MCP server. Your AI client talks to it at one URL:</p>
    <pre>${url}</pre>

    <h2 id="quick-start">Quick start</h2>
    <ol><li><a href="/signup">Create an account</a> and connect Meta Ads${p.google ? ' and/or Google Ads' : ''} on the dashboard.</li>
      <li>On <a href="/dashboard/accounts">Accounts</a>, choose which ad accounts the AI may use.</li>
      <li>Add the URL above to your AI client using one of the guides below, then ask a question like <i>"List my active campaigns"</i>.</li></ol>
    <p>There are two ways to authenticate. <b>OAuth</b> (Claude, ChatGPT and most desktop clients): add the URL and click Connect; you'll log in to ${esc(BRAND)} and approve access. <b>Private link</b> (Cursor, n8n, scripts): copy the link with your secret from the dashboard, or send it as <code>Authorization: Bearer vxr_…</code>.</p>

    <h2 id="claude">Claude (claude.ai and Claude Desktop)</h2>
    <ol><li>Open <b>Settings → Connectors</b> and click <b>Add custom connector</b>.</li>
      <li>Name it <i>${esc(BRAND)} Ads</i> and paste <code>${url}</code>.</li>
      <li>Click <b>Connect</b>, log in to ${esc(BRAND)} and approve. In a chat, enable the connector from the tools menu.</li></ol>

    <h2 id="chatgpt">ChatGPT</h2>
    <ol><li>Go to <b>Settings → Apps &amp; Connectors → Advanced settings</b> and turn on <b>Developer mode</b>.</li>
      <li>Click <b>Create</b>, name it, and paste <code>${url}</code> as the MCP server URL.</li>
      <li>Choose <b>OAuth</b> as the authentication, save, and approve access when asked.</li></ol>

    <h2 id="claude-code">Claude Code</h2>
    <pre>claude mcp add --transport http ${esc(BRAND.toLowerCase())}-ads ${url}</pre>
    <p>Then run <code>/mcp</code> in Claude Code and choose <b>Authenticate</b>.</p>

    <h2 id="cursor">Cursor and VS Code</h2>
    <p>Add to <code>.cursor/mcp.json</code> (or your editor's MCP settings). Clients that support OAuth will prompt you to log in; otherwise use your private link from the dashboard as the URL.</p>
    <pre>{
  "mcpServers": {
    "${esc(BRAND.toLowerCase())}-ads": { "url": "${url}" }
  }
}</pre>

    <h2 id="gemini">Gemini CLI</h2>
    <p>Add to <code>~/.gemini/settings.json</code>, using your private link from the dashboard:</p>
    <pre>{ "mcpServers": { "${esc(BRAND.toLowerCase())}-ads": { "httpUrl": "${url}/vxr_YOUR_SECRET" } } }</pre>

    <h2 id="api">n8n, scripts and other API clients</h2>
    <p>Send JSON-RPC <code>POST</code> requests to <code>${url}</code> with the header <code>Authorization: Bearer vxr_YOUR_SECRET</code>. The server is stateless Streamable HTTP, so no session handshake is required.</p>
    <pre>curl ${url} -H "Authorization: Bearer vxr_YOUR_SECRET" \\
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \\
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'</pre>

    <h2 id="tools">Tool list</h2>
    <p>Tools whose names contain <i>create, update, pause, enable, remove, add, set, upload</i> change your accounts and are marked so your AI asks before running them.</p>
    <h3>Meta Ads (${p.metaTools.length})</h3>${toolList(p.metaTools)}
    ${p.google ? `<h3>Google Ads (${p.googleTools.length})</h3>${toolList(p.googleTools)}` : ''}

    <h2 id="limits">Limits and errors</h2>
    <ul><li><b>Monthly calls:</b> each tool run is one call. When you reach your plan's limit, the AI receives a message saying so and nothing runs until the 1st of next month (UTC) or until you upgrade.</li>
      <li><b>Ad accounts:</b> calls that name an ad account you haven't enabled are blocked. Enable accounts on the Accounts page, up to your plan's limit.</li>
      <li><b>Expired connections:</b> Meta access lasts about 60 days. When it expires, the AI is told to ask you to reconnect, and the dashboard shows a reconnect button.</li>
      <li><b>Platform rate limits:</b> Meta and Google throttle heavy usage per ad account. Tools retry automatically with backoff.</li></ul>

    <h2 id="tracing">Call log and tracing</h2>
    <p>The <a href="/dashboard/activity">Activity</a> page lists every call: time, AI client, tool, ad account, status and duration. Open a call to see its arguments, the response it returned, and every underlying Meta Graph API or Google Ads API request it made, with access tokens redacted. How long calls are kept depends on your plan.</p>
  </article>
</div>`;
}

// ============================================================================
// Security
// ============================================================================
export const securityPage = () => `<div class="container doc" style="grid-template-columns:minmax(0,1fr)"><article class="prose" style="margin:0 auto">
  <h1>Security</h1>
  <p>${esc(BRAND)} sits between your AI assistant and your ad accounts. Here is how we protect that position.</p>
  <h2>Credentials</h2>
  <ul><li>Meta and Google tokens are encrypted at rest with AES-256-GCM. They are only decrypted in memory to make an API request.</li>
    <li>Platform credentials are never sent to your AI client or to the model provider. The AI only sees tool results.</li>
    <li>Private MCP links are stored as SHA-256 hashes for lookup. OAuth access tokens expire after one hour and refresh tokens rotate on every use.</li>
    <li>Passwords are hashed with scrypt.</li></ul>
  <h2>Access control</h2>
  <ul><li>You choose which ad accounts the AI may use; calls to any other account are blocked and logged.</li>
    <li>Tools that change accounts carry MCP "destructive" and "write" hints, so clients ask for confirmation.</li>
    <li>You can disconnect a platform, rotate your link, or revoke an individual AI app at any time.</li></ul>
  <h2>Transparency</h2>
  <ul><li>Every tool call is logged with its arguments, a truncated response and the upstream API calls, with secrets redacted, so you can audit exactly what happened.</li></ul>
  <h2>Infrastructure</h2>
  <ul><li>All traffic uses TLS. Tool services run on a private network interface and are not reachable from the internet.</li>
    <li>Payments are handled by ${PROCESSOR}; card data never touches our servers.</li></ul>
  <h2>Data</h2>
  <ul><li>We don't sell your data or use it to train AI models.</li>
    <li>You can delete your account and all associated data from the billing page, or ask us at <a href="mailto:${esc(SUPPORT)}">${esc(SUPPORT)}</a>.</li></ul>
  <h2>Reporting a vulnerability</h2>
  <p>Email <a href="mailto:${esc(SUPPORT)}">${esc(SUPPORT)}</a>. We respond within two business days.</p>
</article></div>`;

// ============================================================================
// Legal (templates: have them reviewed by a lawyer before launch)
// ============================================================================
const legalShell = (title: string, updated: string, body: string) => `<div class="container doc" style="grid-template-columns:minmax(0,1fr)"><article class="prose" style="margin:0 auto">
  <span class="pill">Legal</span><h1 style="margin-top:16px">${title}</h1><p class="updated">Last updated ${updated}</p>${body}</article></div>`;

const UPDATED = '29 November 2026';
const entity = () => `${esc(config.company.legalName)}${config.company.address ? `, ${esc(config.company.address)}` : ''}`;

export const privacyPage = () =>
  legalShell(
    'Privacy policy',
    UPDATED,
    `<p>This policy explains how ${entity()} ("${esc(BRAND)}", "we") handles personal data when you use ${esc(config.baseUrl)} and the ${esc(BRAND)} MCP server (the "Service").</p>
  <h2>Data we collect</h2>
  <ul><li><b>Account data:</b> your email address and a hashed password.</li>
    <li><b>Connected platform data:</b> when you connect Meta or Google Ads, we receive an access token (and for Google a refresh token), your platform user ID and name or email, and the list of ad accounts you granted. We access ad account data only when your AI client calls a tool.</li>
    <li><b>Usage data:</b> for each tool call, the tool name, arguments, a truncated response, the platform API requests made, duration, outcome, and the AI client's name and user agent.</li>
    <li><b>Billing data:</b> ${PROCESSOR} processes payments as Merchant of Record. We receive your plan, subscription status and ${PROCESSOR} customer ID, not card details.</li></ul>
  <h2>How we use it</h2>
  <ul><li>To provide the Service: run the tools your AI client requests against the ad accounts you enabled.</li>
    <li>To show you your call log and usage, enforce plan limits, and bill you.</li>
    <li>To secure the Service, debug problems and respond to support requests.</li></ul>
  <p>We do not sell personal data, use it for advertising, or use it to train AI models. Data obtained through Meta and Google APIs is used only to provide the features you request, in line with the Meta Platform Terms and the Google API Services User Data Policy, including its Limited Use requirements.</p>
  <h2>Sharing</h2>
  <p>We share data only with service providers that help run the Service (hosting, database, ${PROCESSOR} for payments), with Meta and Google when executing your requests, and when required by law. Tool results are returned to the AI client you connected, which processes them under its own privacy policy.</p>
  <h2>Retention</h2>
  <p>Call logs are kept for your plan's retention period (7 days to 1 year) and deleted after at most 400 days. Platform tokens are deleted when you disconnect. Account data is deleted when you delete your account.</p>
  <h2>Your rights</h2>
  <p>You can access, export, correct or delete your data. Delete your account from the billing page, or email <a href="mailto:${esc(SUPPORT)}">${esc(SUPPORT)}</a>. See also our <a href="/data-deletion">data deletion instructions</a>.</p>
  <h2>Security</h2><p>See our <a href="/security">security page</a>.</p>
  <h2>Contact</h2><p>${entity()} · <a href="mailto:${esc(SUPPORT)}">${esc(SUPPORT)}</a></p>`,
  );

export const termsPage = () =>
  legalShell(
    'Terms of service',
    UPDATED,
    `<p>These terms are an agreement between you and ${entity()} ("${esc(BRAND)}", "we") for use of the ${esc(BRAND)} website and MCP server (the "Service"). By creating an account you accept them.</p>
  <h2>The Service</h2>
  <p>${esc(BRAND)} lets AI assistants you choose call tools that read and change your Meta and Google Ads accounts. You are responsible for the AI clients you connect, the instructions you give them, and every change you approve. Ad spend is billed by Meta and Google directly to you; we are not responsible for ad spend, campaign results or platform decisions.</p>
  <h2>Your account</h2>
  <p>Keep your credentials and private MCP link secret. You must have authority to manage the ad accounts you connect and must comply with the Meta and Google advertising policies.</p>
  <h2>Plans and payment</h2>
  <p>Paid plans are billed in advance, monthly or yearly, in US dollars. Our order process is conducted by our online reseller ${PROCESSOR}, which is the Merchant of Record for all orders and handles billing, taxes and refunds. Subscriptions renew automatically until cancelled. Plan limits (tool calls per month, ad accounts) are described on the <a href="/pricing">pricing page</a>. Refunds follow our <a href="/refunds">refund policy</a>.</p>
  <h2>Acceptable use</h2>
  <p>Do not use the Service to break the law, violate platform policies, attempt to access accounts you are not authorised for, overload or reverse-engineer the Service, or resell it without our permission.</p>
  <h2>Availability</h2>
  <p>We work to keep the Service available but provide it "as is", without warranties of any kind. Meta and Google may change or limit their APIs at any time, which can affect features.</p>
  <h2>Liability</h2>
  <p>To the extent allowed by law, our total liability for any claim is limited to the fees you paid us in the 12 months before the claim, and we are not liable for indirect or consequential losses, including lost profits or ad spend.</p>
  <h2>Termination</h2>
  <p>You can stop using the Service and delete your account at any time. We may suspend accounts that violate these terms.</p>
  <h2>Changes</h2><p>We may update these terms and will notify you of material changes by email or in the dashboard.</p>
  <h2>Contact</h2><p><a href="mailto:${esc(SUPPORT)}">${esc(SUPPORT)}</a></p>`,
  );

export const refundsPage = () =>
  legalShell(
    'Cancellation &amp; refund policy',
    UPDATED,
    `<p>Payments are processed by ${PROCESSOR}, our Merchant of Record.</p>
  <h2>Cancellation</h2>
  <p>You can cancel a subscription at any time from the <a href="/dashboard/billing">billing page</a>. You keep access until the end of the period you paid for, and you are not charged again.</p>
  <h2>Refunds</h2>
  <ul><li><b>14-day guarantee:</b> if the Service doesn't work for you, request a full refund of your first payment for a new subscription within 14 days.</li>
    <li><b>Renewals:</b> renewal payments are not refunded, but you can cancel at any time and keep access until the end of the paid period.</li>
    <li><b>Downgrades:</b> plan changes are prorated automatically.</li></ul>
  <p>To request a refund, email <a href="mailto:${esc(SUPPORT)}">${esc(SUPPORT)}</a> from your account email, or contact ${PROCESSOR} through the link on your receipt. Approved refunds go back to the original payment method within 5–10 business days.</p>
  <h2>Service delivery</h2>
  <p>${esc(BRAND)} is an online software service. Nothing is shipped physically. Your plan is active immediately after payment, and you can use it from your dashboard and your AI client straight away. If access isn't active within 1 hour of payment, email <a href="mailto:${esc(SUPPORT)}">${esc(SUPPORT)}</a>.</p>`,
  );

export const contactPage = () =>
  legalShell(
    'Contact us',
    UPDATED,
    `<p>Questions about ${esc(BRAND)}, your account, billing or a refund? We're happy to help.</p>
  <h2>Email</h2>
  <p><a href="mailto:${esc(SUPPORT)}">${esc(SUPPORT)}</a>. We reply within 1–2 business days.</p>
  ${config.company.phone ? `<h2>Phone</h2><p><a href="tel:${esc(config.company.phone.replace(/\s+/g, ''))}">${esc(config.company.phone)}</a></p>` : ''}
  <h2>Business details</h2>
  <p>${esc(config.company.legalName)}${config.company.address ? `<br>${esc(config.company.address)}` : ''}</p>
  <h2>Helpful links</h2>
  <ul><li><a href="/pricing">Pricing</a></li><li><a href="/refunds">Cancellation &amp; refund policy</a></li><li><a href="/terms">Terms of service</a></li><li><a href="/privacy">Privacy policy</a></li><li><a href="/data-deletion">Delete your data</a></li></ul>`,
  );

export const dataDeletionPage = (code?: string, status?: string) =>
  legalShell(
    'Data deletion',
    UPDATED,
    `${code ? `<div class="note" style="background:var(--ok-soft);color:var(--ok)">${icon('check')}<span>Deletion request <b>${esc(code)}</b>: ${esc(status ?? 'not found')}.</span></div>` : ''}
  <p>You can delete the data ${esc(BRAND)} holds about you at any time.</p>
  <h2>Remove a platform connection</h2>
  <p>On the dashboard, click <b>Disconnect</b> next to Meta Ads or Google Ads. We delete the stored tokens and the cached list of ad accounts immediately.</p>
  <h2>Remove ${esc(BRAND)} from Facebook</h2>
  <p>In Facebook, go to <b>Settings &amp; privacy → Settings → Apps and websites</b>, find ${esc(BRAND)} and click <b>Remove</b>. Meta notifies us and we delete your Meta connection automatically.</p>
  <h2>Delete your whole account</h2>
  <p>On the <a href="/dashboard/billing">billing page</a>, click <b>Delete account</b>. This cancels any subscription and permanently deletes your account, connections, MCP links and call log. Or email <a href="mailto:${esc(SUPPORT)}">${esc(SUPPORT)}</a> from your account email and we will do it within 30 days.</p>`,
  );

// ============================================================================
// OAuth consent
// ============================================================================
export const consentPage = (p: { clientName: string; reqId: string; email: string; redirectHost: string }) => `
<div class="auth-wrap"><div class="card auth-card consent">
  ${LOGO}
  <h1>Connect ${esc(p.clientName)}?</h1>
  <p class="muted small"><b>${esc(p.clientName)}</b> (${esc(p.redirectHost)}) wants to use your ${esc(BRAND)} account <b>${esc(p.email)}</b>.</p>
  <ul><li>Read campaigns, ads, audiences and performance in the ad accounts you enabled</li>
    <li>Create, edit, pause and remove ads when you approve it in the app</li>
    <li>Calls count toward your plan and appear in your call log</li></ul>
  <form method="post" action="/oauth/consent">
    <input type="hidden" name="req" value="${esc(p.reqId)}">
    <div class="actions" style="margin-top:20px">
      <button class="btn btn-lg" name="decision" value="approve" style="flex:1">Allow access</button>
      <button class="btn btn-ghost btn-lg" name="decision" value="deny">Cancel</button>
    </div>
  </form>
  <p class="small faint" style="margin-top:16px">You can revoke access any time on your dashboard. Not ${esc(p.email)}? <a href="#" onclick="document.getElementById('lo').submit();return false">Log out</a></p>
  <form id="lo" method="post" action="/logout"><input type="hidden" name="next" value="/oauth/consent?req=${esc(p.reqId)}"></form>
</div></div>`;
