import { config } from './config.js';
import { type Brand, brand } from './brandIcons.js';
import { PROVIDERS, type ProviderId } from './auth.js';
import { LOGO, esc, fmtDate, icon, timeAgo } from './views.js';

/** Log in, sign up, forgot/reset password, email verification and Account settings pages. */

const LOGOS: Record<ProviderId, Brand> = { google: 'google', github: 'github', microsoft: 'microsoft', facebook: 'facebook', linkedin: 'linkedin' };

const socialButtons = (providers: ProviderId[], next: string, verb: string) =>
  providers.length
    ? `<div class="social">${providers
        .map((p) => `<a class="btn btn-ghost btn-block social-btn" href="/auth/${p}/start?next=${encodeURIComponent(next)}">${brand(LOGOS[p], 18)}<span>${verb} with ${PROVIDERS[p].label}</span></a>`)
        .join('')}</div>
      <div class="or"><span>or</span></div>`
    : '';

/** Password field with a show/hide toggle. */
const passwordField = (id: string, label: string, autocomplete: string, placeholder = '', extra = '') => `
  <label for="${id}">${label}${extra}</label>
  <div class="pw"><input class="input" id="${id}" name="${id}" type="password" required minlength="8" autocomplete="${autocomplete}" placeholder="${esc(placeholder)}">
    <button type="button" class="pw-toggle" data-pw="${id}" aria-label="Show password">${icon('search', 15)}<span class="label">Show</span></button></div>`;

const PW_JS = `<script>document.addEventListener('click',e=>{const b=e.target.closest('[data-pw]');if(!b)return;const i=document.getElementById(b.dataset.pw);const show=i.type==='password';i.type=show?'text':'password';b.querySelector('.label').textContent=show?'Hide':'Show';b.setAttribute('aria-label',show?'Hide password':'Show password');});</script>`;

const shell = (title: string, sub: string, body: string) => `
<div class="auth-wrap"><div class="card auth-card">
  ${LOGO}
  <h1>${title}</h1>
  <p class="muted small">${sub}</p>
  ${body}
</div></div>${PW_JS}`;

export function loginPage(p: { next: string; email?: string; providers: ProviderId[] }) {
  return shell(
    'Welcome back',
    'Log in to manage your ad connections, plan and call log.',
    `${socialButtons(p.providers, p.next, 'Continue')}
    <form method="post" action="/login">
      <input type="hidden" name="next" value="${esc(p.next)}">
      <label for="email">Email</label>
      <input class="input" id="email" name="email" type="email" required value="${esc(p.email ?? '')}" autocomplete="email" placeholder="you@company.com" ${p.providers.length ? '' : 'autofocus'}>
      ${passwordField('password', 'Password', 'current-password', '', `<a class="label-link" href="/forgot${p.email ? `?email=${encodeURIComponent(p.email)}` : ''}">Forgot password?</a>`)}
      <button class="btn btn-lg btn-block" type="submit" style="margin-top:18px">Log in</button>
    </form>
    <p class="small muted" style="margin-top:16px;text-align:center">New here? <a href="/signup?next=${encodeURIComponent(p.next)}">Create an account</a></p>`,
  );
}

export function signupPage(p: { next: string; providers: ProviderId[] }) {
  return shell(
    'Create your account',
    'Free plan, no credit card. Connect your ad accounts to your AI in two minutes.',
    `${socialButtons(p.providers, p.next, 'Sign up')}
    <form method="post" action="/signup">
      <input type="hidden" name="next" value="${esc(p.next)}">
      <label for="email">Work email</label>
      <input class="input" id="email" name="email" type="email" required autocomplete="email" placeholder="you@company.com">
      ${passwordField('password', 'Password', 'new-password', 'At least 8 characters')}
      <button class="btn btn-lg btn-block" type="submit" style="margin-top:18px">Create account</button>
    </form>
    <p class="small faint" style="margin-top:12px;text-align:center">By creating an account you agree to the <a href="/terms" target="_blank">Terms of service</a> and <a href="/privacy" target="_blank">Privacy policy</a>.</p>
    <p class="small muted" style="margin-top:8px;text-align:center">Already have an account? <a href="/login?next=${encodeURIComponent(p.next)}">Log in</a></p>
    <div class="auth-points">
      <span>${icon('check', 14)} Meta and Google Ads: insights, reporting and campaign management</span>
      <span>${icon('check', 14)} Works with Claude, ChatGPT, Cursor &amp; any MCP client</span>
      <span>${icon('check', 14)} Disconnect anytime</span>
    </div>`,
  );
}

export const forgotPage = (email = '', sent = false) =>
  shell(
    sent ? 'Check your email' : 'Reset your password',
    sent
      ? `If an account exists for <b>${esc(email)}</b>, we've sent a link to reset your password. It expires in 1 hour.`
      : "Enter your account's email and we'll send you a link to choose a new password.",
    sent
      ? `<p class="small muted" style="margin-top:16px">No email after a few minutes? Check spam, or <a href="/forgot?email=${encodeURIComponent(email)}">send it again</a>.</p>
         <a class="btn btn-ghost btn-block" href="/login" style="margin-top:14px">Back to log in</a>`
      : `<form method="post" action="/forgot">
          <label for="email">Email</label>
          <input class="input" id="email" name="email" type="email" required autocomplete="email" value="${esc(email)}" placeholder="you@company.com" autofocus>
          <button class="btn btn-lg btn-block" type="submit" style="margin-top:18px">Send reset link</button>
        </form>
        <p class="small muted" style="margin-top:16px;text-align:center"><a href="/login">Back to log in</a></p>`,
  );

export const resetPage = (token: string, email: string) =>
  shell(
    'Choose a new password',
    `For <b>${esc(email)}</b>. You'll be signed out on every other device.`,
    `<form method="post" action="/reset">
      <input type="hidden" name="token" value="${esc(token)}">
      ${passwordField('password', 'New password', 'new-password', 'At least 8 characters')}
      ${passwordField('confirm', 'Confirm new password', 'new-password')}
      <button class="btn btn-lg btn-block" type="submit" style="margin-top:18px">Save password and log in</button>
    </form>`,
  );

export const linkProblemPage = (title: string, message: string, action: { href: string; label: string }) =>
  shell(title, message, `<a class="btn btn-lg btn-block" href="${esc(action.href)}" style="margin-top:18px">${esc(action.label)}</a>`);

/** Banner shown inside the app until the email is confirmed. */
export const verifyBanner = (email: string) => `
<div class="container"><div class="flash" style="background:var(--warn-soft);color:var(--warn);align-items:center;flex-wrap:wrap">
  ${icon('alert')}<span>Confirm <b>${esc(email)}</b> so we can send you billing and security notices. Check your inbox for the link.</span>
  <form method="post" action="/verify/resend" style="margin-left:auto"><button class="btn btn-ghost btn-sm">Resend email</button></form>
</div></div>`;

// ---------------- Account settings ----------------
export function accountPage(p: {
  user: { email: string; name: string | null; hasPassword: boolean; verified: boolean; created_at: Date };
  identities: { provider: ProviderId; email: string | null; created_at: Date; last_login_at: Date | null }[];
  providers: ProviderId[];
  sessions: number;
}) {
  const linked = new Set(p.identities.map((i) => i.provider));
  const methods = (p.user.hasPassword ? 1 : 0) + p.identities.length;
  const rows = (['google', 'github', 'microsoft', 'facebook', 'linkedin'] as ProviderId[])
    .filter((id) => linked.has(id) || p.providers.includes(id))
    .map((id) => {
      const i = p.identities.find((x) => x.provider === id);
      const action = i
        ? methods <= 1
          ? '<span class="small faint">Only sign-in method</span>'
          : `<form method="post" action="/account/unlink" onsubmit="return confirm('Remove ${PROVIDERS[id].label} sign-in?')"><input type="hidden" name="provider" value="${id}"><button class="btn btn-danger btn-sm">Remove</button></form>`
        : `<a class="btn btn-ghost btn-sm" href="/auth/${id}/start?mode=link&next=${encodeURIComponent('/dashboard/account')}">Connect</a>`;
      return `<div class="row-item"><span class="method">${brand(LOGOS[id], 18)}<span><b>${PROVIDERS[id].label}</b><span class="small faint">${i ? `${esc(i.email ?? 'connected')} · last used ${timeAgo(i.last_login_at)}` : 'Not connected'}</span></span></span>${action}</div>`;
    })
    .join('');
  return `<div class="container" style="padding-bottom:40px">
  <div class="page-head"><div><h1>Account</h1><p class="muted">Your sign-in methods, password and security.</p></div></div>
  <div class="dash" style="margin-top:12px">
    <div class="col">
      <div class="card"><div class="card-head"><h2>Profile</h2></div><div class="card-body"><div class="kv">
        <div>${icon('chat', 14)}<span>Email: <b>${esc(p.user.email)}</b> ${p.user.verified ? '<span class="badge ok">confirmed</span>' : '<span class="badge warn">not confirmed</span>'}</span></div>
        ${p.user.name ? `<div>${icon('key', 14)}<span>Name: <b>${esc(p.user.name)}</b></span></div>` : ''}
        <div>${icon('check', 14)}<span>Member since ${fmtDate(p.user.created_at)}</span></div>
      </div>
      ${p.user.verified ? '' : `<form method="post" action="/verify/resend" style="margin-top:12px"><button class="btn btn-ghost btn-sm">Send confirmation email</button></form>`}
      </div></div>

      <div class="card"><div class="card-head"><h2>Sign-in methods</h2><span class="small faint">${methods} active</span></div><div class="card-body" style="padding-top:6px">
        <div class="row-item"><span class="method">${icon('lock', 18)}<span><b>Email and password</b><span class="small faint">${p.user.hasPassword ? 'Password set' : 'No password yet'}</span></span></span><span class="small faint">${p.user.hasPassword ? '' : 'Set one below'}</span></div>
        ${rows || '<p class="small faint">Social sign-in isn’t configured on this server.</p>'}
      </div></div>

      <div class="card"><div class="card-head"><h2>${p.user.hasPassword ? 'Change password' : 'Set a password'}</h2></div><div class="card-body">
        <form method="post" action="/account/password" class="pw-form">
          ${p.user.hasPassword ? `<label for="current" style="margin-top:0">Current password</label><div class="pw"><input class="input" id="current" name="current" type="password" required autocomplete="current-password"><button type="button" class="pw-toggle" data-pw="current" aria-label="Show password">${icon('search', 15)}<span class="label">Show</span></button></div>` : '<p class="small muted" style="margin-bottom:4px">Add a password so you can also log in with your email.</p>'}
          <label for="password">New password</label>
          <div class="pw"><input class="input" id="password" name="password" type="password" required minlength="8" autocomplete="new-password" placeholder="At least 8 characters"><button type="button" class="pw-toggle" data-pw="password" aria-label="Show password">${icon('search', 15)}<span class="label">Show</span></button></div>
          <button class="btn btn-sm" style="margin-top:14px">${p.user.hasPassword ? 'Change password' : 'Set password'}</button>
        </form>
        ${p.user.hasPassword ? `<p class="small faint" style="margin-top:10px">Forgot it? <a href="/forgot?email=${encodeURIComponent(p.user.email)}">Get a reset link</a>.</p>` : ''}
      </div></div>
    </div>
    <aside class="col">
      <div class="card card-pad"><h2 style="font-size:16px">Sessions</h2>
        <p class="small muted" style="margin:6px 0 12px">You're signed in on ${p.sessions} browser${p.sessions === 1 ? '' : 's'}.</p>
        <form method="post" action="/account/sessions" onsubmit="return confirm('Sign out of every other browser?')"><button class="btn btn-ghost btn-sm">Sign out other browsers</button></form>
      </div>
      <div class="card card-pad"><h2 style="font-size:16px">Delete account</h2>
        <p class="small muted" style="margin:6px 0 12px">Cancel any subscription first, then delete everything from the billing page.</p>
        <a class="btn btn-danger btn-sm" href="/dashboard/billing">Go to billing</a>
      </div>
    </aside>
  </div>
</div>${PW_JS}`;
}
