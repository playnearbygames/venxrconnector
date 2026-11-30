import express, { type Request, type Response } from 'express';
import { rateLimit } from 'express-rate-limit';
import { config } from '../config.js';
import { hashPassword, sha256, verifyPassword } from '../crypto.js';
import { one, query } from '../db.js';
import {
  type FlowState,
  PROVIDERS,
  SignInError,
  beginFlow,
  consumeEmailToken,
  enabledProviders,
  finishFlow,
  identitiesFor,
  isProvider,
  peekEmailToken,
  providerEnabled,
  resolveSocialUser,
  sendPasswordResetEmail,
  sendVerificationEmail,
  unlinkIdentity,
} from '../auth.js';
import { type User, createUser, deleteSession, findUserByEmail } from '../repo.js';
import { accountPage, forgotPage, linkProblemPage, loginPage, resetPage, signupPage } from '../authPages.js';
import { SESSION_COOKIE, currentUser, render, requireUser, safeNext, startSession } from './web.js';

/**
 * Sign-up, log-in, social sign-in, password reset, email verification and Account settings.
 *   /signup /login /logout
 *   /auth/:provider/start → provider → /auth/:provider/callback
 *   /forgot → email → /reset?token=…        /verify?token=…   /verify/resend
 *   /dashboard/account, /account/password, /account/unlink, /account/sessions
 */

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const FLOW_COOKIE = 'auth_flow';
const BRAND = config.company.name;

const back = (res: Response, path: string, err: string) => res.redirect(`${path}${path.includes('?') ? '&' : '?'}err=${encodeURIComponent(err)}`);
const suspendedMsg = () => `This account is suspended. Contact ${config.company.supportEmail} for help.`;

export function authRouter() {
  const r = express.Router();
  const form = express.urlencoded({ extended: false });
  const limiter = rateLimit({ windowMs: 15 * 60_000, limit: 20, standardHeaders: 'draft-8', legacyHeaders: false, message: 'Too many attempts. Try again in 15 minutes.' });
  // Reset/verify emails: tighter, so the form can't be used to spam an inbox.
  const emailLimiter = rateLimit({ windowMs: 60 * 60_000, limit: 6, standardHeaders: 'draft-8', legacyHeaders: false, message: 'Too many emails requested. Try again in an hour.' });
  const loggedInGoHome = (req: Request, res: Response, next: () => void) => (res.locals.user ? res.redirect(safeNext(req.query.next)) : next());

  // ================= Email + password =================
  r.get('/signup', loggedInGoHome, (req, res) => render(res, req, `Sign up · ${BRAND}`, signupPage({ next: safeNext(req.query.next), providers: enabledProviders() })));
  r.post('/signup', limiter, form, async (req, res) => {
    const next = safeNext(req.body.next);
    const email = String(req.body.email ?? '').trim().toLowerCase();
    const password = String(req.body.password ?? '');
    if (!EMAIL_RE.test(email)) return back(res, `/signup?next=${encodeURIComponent(next)}`, 'Enter a valid email address.');
    if (password.length < 8) return back(res, `/signup?next=${encodeURIComponent(next)}`, 'Use at least 8 characters for your password.');
    const existing = await findUserByEmail(email);
    if (existing) {
      const hint = existing.password_hash ? 'Log in instead.' : 'It was created with Google, GitHub or another provider: use that button, or reset your password to add one.';
      return back(res, `/login?next=${encodeURIComponent(next)}`, `An account with that email already exists. ${hint}`);
    }
    const user = await createUser(email, await hashPassword(password));
    await sendVerificationEmail(user!).catch((e) => console.warn('[auth] verification email failed', e.message));
    await startSession(res, user!.id);
    res.redirect(next);
  });

  r.get('/login', loggedInGoHome, (req, res) =>
    render(res, req, `Log in · ${BRAND}`, loginPage({ next: safeNext(req.query.next), email: typeof req.query.email === 'string' ? req.query.email : '', providers: enabledProviders() })),
  );
  r.post('/login', limiter, form, async (req, res) => {
    const next = safeNext(req.body.next);
    const email = String(req.body.email ?? '').trim().toLowerCase();
    const loginUrl = `/login?next=${encodeURIComponent(next)}&email=${encodeURIComponent(email)}`;
    const user = await findUserByEmail(email);
    if (user && !user.password_hash)
      return back(res, loginUrl, 'This account signs in with Google, GitHub or another provider. Use that button, or choose “Forgot password?” to add a password.');
    if (!user || !(await verifyPassword(String(req.body.password ?? ''), user.password_hash!))) return back(res, loginUrl, 'Wrong email or password.');
    if (user.suspended_at) return back(res, '/login', suspendedMsg());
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

  // ================= Social sign-in =================
  r.get('/auth/:provider/start', limiter, (req, res) => {
    const provider = req.params.provider;
    if (!isProvider(provider) || !providerEnabled(provider)) return back(res, '/login', 'That sign-in option isn’t available.');
    const mode = req.query.mode === 'link' ? 'link' : 'login';
    if (mode === 'link' && !res.locals.user) return res.redirect('/login?next=/dashboard/account');
    const { url, flow } = beginFlow(provider, safeNext(req.query.next), mode);
    res.cookie(FLOW_COOKIE, Buffer.from(JSON.stringify(flow)).toString('base64url'), {
      httpOnly: true,
      sameSite: 'lax',
      secure: config.isProd,
      maxAge: 10 * 60_000,
    });
    res.redirect(url);
  });

  r.get('/auth/:provider/callback', async (req, res) => {
    const provider = req.params.provider;
    let flow: FlowState | null = null;
    try {
      flow = JSON.parse(Buffer.from(String(req.cookies?.[FLOW_COOKIE] ?? ''), 'base64url').toString('utf8'));
    } catch {
      flow = null;
    }
    res.clearCookie(FLOW_COOKIE);
    const failTo = flow?.mode === 'link' ? '/dashboard/account' : '/login';
    const { code, state, error, error_description } = req.query as Record<string, string | undefined>;
    if (!isProvider(provider) || !flow || flow.provider !== provider || !state || state !== flow.state)
      return back(res, failTo, 'That sign-in attempt expired or was opened in another browser. Try again.');
    if (error) return back(res, failTo, error === 'access_denied' ? 'Sign-in was cancelled.' : `${PROVIDERS[provider].label} said: ${error_description ?? error}`);
    if (!code) return back(res, failTo, 'Sign-in failed. Try again.');
    try {
      const profile = await finishFlow(flow, code);
      const current = (res.locals.user as User | null) ?? null;
      const { user, created, linked } = await resolveSocialUser(provider, profile, flow.mode, current);
      if (flow.mode === 'link') return res.redirect(`/dashboard/account?msg=${encodeURIComponent(`${PROVIDERS[provider].label} sign-in connected.`)}`);
      if (user.suspended_at) return back(res, '/login', suspendedMsg());
      await startSession(res, user.id);
      const msg = created ? `Welcome to ${BRAND}!` : linked ? `${PROVIDERS[provider].label} is now linked to your account.` : '';
      res.redirect(msg ? `${flow.next}${flow.next.includes('?') ? '&' : '?'}msg=${encodeURIComponent(msg)}` : flow.next);
    } catch (err) {
      if (!(err instanceof SignInError)) console.error(`[auth] ${provider} sign-in failed`, err);
      back(res, failTo, err instanceof SignInError ? err.message : `${PROVIDERS[provider].label} sign-in failed. Try again, or use email.`);
    }
  });

  // ================= Forgot / reset password =================
  r.get('/forgot', (req, res) => render(res, req, `Reset password · ${BRAND}`, forgotPage(typeof req.query.email === 'string' ? req.query.email : '')));
  r.post('/forgot', emailLimiter, form, async (req, res) => {
    const email = String(req.body.email ?? '').trim().toLowerCase();
    if (!EMAIL_RE.test(email)) return back(res, '/forgot', 'Enter a valid email address.');
    const user = await findUserByEmail(email);
    // Same answer whether or not the account exists, so this page can't be used to discover accounts.
    if (user && !user.suspended_at) await sendPasswordResetEmail(user).catch((e) => console.error('[auth] reset email failed', e));
    render(res, req, `Check your email · ${BRAND}`, forgotPage(email, true));
  });

  r.get('/reset', async (req, res) => {
    const token = String(req.query.token ?? '');
    const t = token ? await peekEmailToken(token, 'reset') : null;
    if (!t) return render(res, req, 'Link expired', linkProblemPage('This link has expired', 'Reset links work once and expire after 1 hour. Request a new one.', { href: '/forgot', label: 'Send a new link' }));
    render(res, req, `Choose a new password · ${BRAND}`, resetPage(token, t.email));
  });
  r.post('/reset', limiter, form, async (req, res) => {
    const token = String(req.body.token ?? '');
    const password = String(req.body.password ?? '');
    const retry = `/reset?token=${encodeURIComponent(token)}`;
    if (password.length < 8) return back(res, retry, 'Use at least 8 characters.');
    if (password !== String(req.body.confirm ?? '')) return back(res, retry, 'The two passwords don’t match.');
    const t = await consumeEmailToken(token, 'reset');
    if (!t) return back(res, '/forgot', 'That link has expired. Request a new one.');
    // A reset proves the inbox, so it also confirms the email. Every other session is signed out.
    await query('update users set password_hash = $2, email_verified_at = coalesce(email_verified_at, now()) where id = $1', [t.user_id, await hashPassword(password)]);
    await query('delete from sessions where user_id = $1', [t.user_id]);
    const user = await one<User>('select * from users where id = $1', [t.user_id]);
    if (user?.suspended_at) return back(res, '/login', suspendedMsg());
    await startSession(res, t.user_id);
    res.redirect('/dashboard?msg=' + encodeURIComponent('Password saved. You’re logged in.'));
  });

  // ================= Email verification =================
  r.get('/verify', async (req, res) => {
    const t = await consumeEmailToken(String(req.query.token ?? ''), 'verify');
    if (!t)
      return render(res, req, 'Link expired', linkProblemPage('This link has expired', 'Confirmation links expire after 3 days. Log in to get a new one.', { href: res.locals.user ? '/dashboard/account' : '/login', label: res.locals.user ? 'Go to Account' : 'Log in' }));
    await query('update users set email_verified_at = coalesce(email_verified_at, now()) where id = $1', [t.user_id]);
    res.redirect((res.locals.user ? '/dashboard' : '/login') + '?msg=' + encodeURIComponent('Email confirmed. Thanks!'));
  });
  r.post('/verify/resend', emailLimiter, requireUser, async (req, res) => {
    const user = currentUser(res);
    const to = safeNext(req.get('referer') ? new URL(req.get('referer')!).pathname : '/dashboard');
    if (user.email_verified_at) return res.redirect(`${to}?msg=${encodeURIComponent('Your email is already confirmed.')}`);
    await sendVerificationEmail(user).catch((e) => console.error('[auth] verification email failed', e));
    res.redirect(`${to}?msg=${encodeURIComponent(`We sent a confirmation link to ${user.email}.`)}`);
  });

  // ================= Account settings =================
  r.get('/dashboard/account', requireUser, async (req, res) => {
    const user = currentUser(res);
    const [identities, sessions] = await Promise.all([
      identitiesFor(user.id),
      one<{ n: number }>('select count(*)::int as n from sessions where user_id = $1 and expires_at > now()', [user.id]),
    ]);
    render(
      res,
      req,
      `Account · ${BRAND}`,
      accountPage({
        user: { email: user.email, name: user.name, hasPassword: Boolean(user.password_hash), verified: Boolean(user.email_verified_at), created_at: user.created_at },
        identities,
        providers: enabledProviders(),
        sessions: sessions?.n ?? 1,
      }),
      'account',
    );
  });

  r.post('/account/password', limiter, form, requireUser, async (req, res) => {
    const user = currentUser(res);
    const password = String(req.body.password ?? '');
    if (user.password_hash && !(await verifyPassword(String(req.body.current ?? ''), user.password_hash)))
      return back(res, '/dashboard/account', 'Your current password is wrong.');
    if (password.length < 8) return back(res, '/dashboard/account', 'Use at least 8 characters.');
    await query('update users set password_hash = $2 where id = $1', [user.id, await hashPassword(password)]);
    // Keep this browser signed in, sign out the rest.
    const raw = req.cookies?.[SESSION_COOKIE];
    await query('delete from sessions where user_id = $1 and id_hash <> $2', [user.id, raw ? sha256(raw) : '']);
    res.redirect('/dashboard/account?msg=' + encodeURIComponent(user.password_hash ? 'Password changed. Other browsers were signed out.' : 'Password set. You can now log in with your email too.'));
  });

  r.post('/account/unlink', form, requireUser, async (req, res) => {
    const provider = String(req.body.provider ?? '');
    if (!isProvider(provider)) return res.sendStatus(400);
    try {
      await unlinkIdentity(currentUser(res), provider);
      res.redirect('/dashboard/account?msg=' + encodeURIComponent(`${PROVIDERS[provider].label} sign-in removed.`));
    } catch (err) {
      back(res, '/dashboard/account', err instanceof SignInError ? err.message : 'Couldn’t remove that sign-in method.');
    }
  });

  r.post('/account/sessions', requireUser, async (req, res) => {
    const raw = req.cookies?.[SESSION_COOKIE];
    const r2 = await query<{ n: number }>(
      `with d as (delete from sessions where user_id = $1 and id_hash <> $2 returning 1) select count(*)::int as n from d`,
      [currentUser(res).id, raw ? sha256(raw) : ''],
    );
    res.redirect('/dashboard/account?msg=' + encodeURIComponent(`Signed out of ${r2[0]?.n ?? 0} other browser${r2[0]?.n === 1 ? '' : 's'}.`));
  });

  return r;
}
