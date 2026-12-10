import { createHash, randomBytes } from 'node:crypto';
import { config } from './config.js';
import { randomToken, sha256 } from './crypto.js';
import { one, query } from './db.js';
import { sendEmail } from './email.js';
import { type User, findUserByEmail } from './repo.js';

/**
 * Sign-in beyond email + password:
 *   - "Continue with Google / GitHub / Microsoft / Facebook / LinkedIn" (OAuth 2.0 / OpenID Connect)
 *   - password reset and email verification links (single-use, hashed, expiring)
 *
 * Linking rules (to stop account takeover through a social login):
 *   - a known identity (provider + provider user id) always signs in to its own user;
 *   - a new identity whose email the provider marks as VERIFIED is linked to the existing account with that email;
 *   - an unverified provider email never takes over an existing account: the user must log in and link it
 *     from Account settings instead.
 */

export type ProviderId = 'google' | 'github' | 'microsoft' | 'facebook' | 'linkedin';

export interface Profile {
  id: string;
  email: string | null;
  emailVerified: boolean;
  name: string | null;
  avatar: string | null;
}

interface ProviderSpec {
  id: ProviderId;
  label: string;
  authorizeUrl: () => string;
  tokenUrl: () => string;
  scope: string;
  pkce: boolean;
  extraAuth?: Record<string, string>;
  profile: (accessToken: string) => Promise<Profile>;
}

const getJson = async (url: string, token: string, headers: Record<string, string> = {}) => {
  const res = await fetch(url, { headers: { authorization: `Bearer ${token}`, accept: 'application/json', 'user-agent': 'venxr-auth', ...headers }, signal: AbortSignal.timeout(15_000) });
  if (!res.ok) throw new Error(`${new URL(url).host} returned ${res.status}`);
  return res.json() as Promise<any>;
};

const metaVersion = () => config.meta.apiVersion || 'v26.0';

export const PROVIDERS: Record<ProviderId, ProviderSpec> = {
  google: {
    id: 'google',
    label: 'Google',
    authorizeUrl: () => 'https://accounts.google.com/o/oauth2/v2/auth',
    tokenUrl: () => 'https://oauth2.googleapis.com/token',
    scope: 'openid email profile',
    pkce: true,
    extraAuth: { prompt: 'select_account' },
    profile: async (t) => {
      const u = await getJson('https://openidconnect.googleapis.com/v1/userinfo', t);
      return { id: String(u.sub), email: u.email ?? null, emailVerified: u.email_verified === true, name: u.name ?? null, avatar: u.picture ?? null };
    },
  },
  github: {
    id: 'github',
    label: 'GitHub',
    authorizeUrl: () => 'https://github.com/login/oauth/authorize',
    tokenUrl: () => 'https://github.com/login/oauth/access_token',
    scope: 'read:user user:email',
    pkce: false,
    extraAuth: { allow_signup: 'true' },
    profile: async (t) => {
      const u = await getJson('https://api.github.com/user', t, { accept: 'application/vnd.github+json' });
      const emails: { email: string; primary: boolean; verified: boolean }[] = await getJson('https://api.github.com/user/emails', t, { accept: 'application/vnd.github+json' }).catch(() => []);
      const primary = emails.find((e) => e.primary && e.verified) ?? emails.find((e) => e.verified);
      return { id: String(u.id), email: primary?.email ?? null, emailVerified: Boolean(primary), name: u.name || u.login || null, avatar: u.avatar_url ?? null };
    },
  },
  microsoft: {
    id: 'microsoft',
    label: 'Microsoft',
    authorizeUrl: () => `https://login.microsoftonline.com/${encodeURIComponent(config.authProviders.microsoft.tenant)}/oauth2/v2.0/authorize`,
    tokenUrl: () => `https://login.microsoftonline.com/${encodeURIComponent(config.authProviders.microsoft.tenant)}/oauth2/v2.0/token`,
    scope: 'openid email profile User.Read',
    pkce: true,
    extraAuth: { prompt: 'select_account' },
    profile: async (t) => {
      const u = await getJson('https://graph.microsoft.com/oidc/userinfo', t);
      const me = u.email ? null : await getJson('https://graph.microsoft.com/v1.0/me?$select=mail,userPrincipalName', t).catch(() => null);
      const email = u.email ?? me?.mail ?? (me?.userPrincipalName?.includes('@') ? me.userPrincipalName : null);
      // Microsoft doesn't say whether the address was verified, so it never auto-links to an existing account.
      return { id: String(u.sub), email: email ?? null, emailVerified: false, name: u.name ?? null, avatar: null };
    },
  },
  facebook: {
    id: 'facebook',
    label: 'Facebook',
    authorizeUrl: () => `https://www.facebook.com/${metaVersion()}/dialog/oauth`,
    tokenUrl: () => `https://graph.facebook.com/${metaVersion()}/oauth/access_token`,
    scope: 'email,public_profile',
    pkce: false,
    profile: async (t) => {
      const u = await getJson(`https://graph.facebook.com/${metaVersion()}/me?fields=id,name,email,picture.type(large)`, t);
      // Facebook only returns confirmed email addresses.
      return { id: String(u.id), email: u.email ?? null, emailVerified: Boolean(u.email), name: u.name ?? null, avatar: u.picture?.data?.url ?? null };
    },
  },
  linkedin: {
    id: 'linkedin',
    label: 'LinkedIn',
    authorizeUrl: () => 'https://www.linkedin.com/oauth/v2/authorization',
    tokenUrl: () => 'https://www.linkedin.com/oauth/v2/accessToken',
    scope: 'openid profile email',
    pkce: false,
    profile: async (t) => {
      const u = await getJson('https://api.linkedin.com/v2/userinfo', t);
      return { id: String(u.sub), email: u.email ?? null, emailVerified: u.email_verified === true, name: u.name ?? null, avatar: u.picture ?? null };
    },
  },
};

export const isProvider = (v: unknown): v is ProviderId => typeof v === 'string' && v in PROVIDERS;
const creds = (p: ProviderId) => config.authProviders[p];
export const providerEnabled = (p: ProviderId) => Boolean(creds(p).clientId && creds(p).clientSecret);
/** Providers shown on the login page, in display order. */
export const enabledProviders = () => (['google', 'github', 'microsoft', 'facebook', 'linkedin'] as ProviderId[]).filter(providerEnabled);
export const redirectUri = (p: ProviderId) => `${config.baseUrl}/auth/${p}/callback`;

// ---------------- OAuth flow ----------------

export interface FlowState {
  state: string;
  verifier: string | null;
  provider: ProviderId;
  next: string;
  mode: 'login' | 'link';
}

/** Builds the provider's sign-in URL and the state to keep in a short-lived cookie. */
export function beginFlow(provider: ProviderId, next: string, mode: 'login' | 'link'): { url: string; flow: FlowState } {
  const spec = PROVIDERS[provider];
  const state = randomToken(24);
  const verifier = spec.pkce ? randomBytes(32).toString('base64url') : null;
  const u = new URL(spec.authorizeUrl());
  u.searchParams.set('client_id', creds(provider).clientId);
  u.searchParams.set('redirect_uri', redirectUri(provider));
  u.searchParams.set('response_type', 'code');
  u.searchParams.set('scope', spec.scope);
  u.searchParams.set('state', state);
  if (verifier) {
    u.searchParams.set('code_challenge', createHash('sha256').update(verifier).digest('base64url'));
    u.searchParams.set('code_challenge_method', 'S256');
  }
  for (const [k, v] of Object.entries(spec.extraAuth ?? {})) u.searchParams.set(k, v);
  return { url: u.href, flow: { state, verifier, provider, next, mode } };
}

/** Exchanges the code and fetches the user's profile. */
export async function finishFlow(flow: FlowState, code: string): Promise<Profile> {
  const spec = PROVIDERS[flow.provider];
  const body = new URLSearchParams({
    client_id: creds(flow.provider).clientId,
    client_secret: creds(flow.provider).clientSecret,
    code,
    redirect_uri: redirectUri(flow.provider),
    grant_type: 'authorization_code',
  });
  if (flow.verifier) body.set('code_verifier', flow.verifier);
  const res = await fetch(spec.tokenUrl(), {
    method: 'POST',
    headers: { 'content-type': 'application/x-www-form-urlencoded', accept: 'application/json' },
    body,
    signal: AbortSignal.timeout(15_000),
  });
  const json: any = await res.json().catch(() => ({}));
  if (!res.ok || !json.access_token) throw new Error(json.error_description || json.error?.message || json.error || `${spec.label} sign-in failed (${res.status})`);
  return spec.profile(json.access_token);
}

export class SignInError extends Error {}

/**
 * Turns a provider profile into a venxr user, following the linking rules above.
 * In link mode, attaches the identity to `current` instead.
 */
export async function resolveSocialUser(provider: ProviderId, p: Profile, mode: 'login' | 'link', current: User | null): Promise<{ user: User; created: boolean; linked: boolean }> {
  const label = PROVIDERS[provider].label;
  const identity = await one<{ user_id: string }>('select user_id from auth_identities where provider = $1 and provider_user_id = $2', [provider, p.id]);

  if (mode === 'link') {
    if (!current) throw new SignInError('Log in first, then connect this sign-in method.');
    if (identity && identity.user_id !== current.id) throw new SignInError(`That ${label} account is already used by another venxr account.`);
    const other = await one('select 1 from auth_identities where user_id = $1 and provider = $2 and provider_user_id <> $3', [current.id, provider, p.id]);
    if (other) throw new SignInError(`Your account already has a different ${label} login. Remove it first.`);
    await upsertIdentity(current.id, provider, p);
    return { user: current, created: false, linked: true };
  }

  if (identity) {
    const user = await one<User>('select * from users where id = $1', [identity.user_id]);
    if (!user) throw new SignInError('That account no longer exists.');
    await query('update auth_identities set last_login_at = now(), email = coalesce($3, email) where provider = $1 and provider_user_id = $2', [provider, p.id, p.email]);
    await fillProfile(user, p);
    return { user, created: false, linked: false };
  }

  if (!p.email) throw new SignInError(`${label} didn't share an email address with us. Sign up with email instead, or allow email access in ${label}.`);
  const email = p.email.toLowerCase();
  const existing = await findUserByEmail(email);
  if (existing) {
    if (!p.emailVerified)
      throw new SignInError(`An account with ${email} already exists. Log in with your password, then connect ${label} under Account settings.`);
    await upsertIdentity(existing.id, provider, p);
    await fillProfile(existing, p);
    return { user: existing, created: false, linked: true };
  }

  const user = await one<User>(
    `insert into users(email, password_hash, email_verified_at, name, avatar_url) values ($1, null, $2, $3, $4) returning *`,
    [email, p.emailVerified ? new Date() : null, p.name, p.avatar],
  );
  await upsertIdentity(user!.id, provider, p);
  if (!p.emailVerified) await sendVerificationEmail(user!).catch((e) => console.warn('[auth] verification email failed', e.message));
  return { user: user!, created: true, linked: false };
}

async function upsertIdentity(userId: string, provider: ProviderId, p: Profile) {
  await query(
    `insert into auth_identities(user_id, provider, provider_user_id, email, last_login_at) values ($1, $2, $3, $4, now())
     on conflict (provider, provider_user_id) do update set last_login_at = now(), email = coalesce(excluded.email, auth_identities.email)`,
    [userId, provider, p.id, p.email],
  );
}

/** Copies name/avatar and the verified flag the first time we learn them. */
async function fillProfile(user: User, p: Profile) {
  const verified = p.emailVerified && p.email?.toLowerCase() === user.email.toLowerCase();
  await query(
    `update users set name = coalesce(name, $2), avatar_url = coalesce(avatar_url, $3),
            email_verified_at = case when $4 and email_verified_at is null then now() else email_verified_at end where id = $1`,
    [user.id, p.name, p.avatar, verified],
  );
}

export const identitiesFor = (userId: string) =>
  query<{ provider: ProviderId; email: string | null; created_at: Date; last_login_at: Date | null }>(
    'select provider, email, created_at, last_login_at from auth_identities where user_id = $1 order by created_at',
    [userId],
  );

/** Removes a social login, refusing if it is the account's only way to sign in. */
export async function unlinkIdentity(user: User, provider: ProviderId) {
  const ids = await identitiesFor(user.id);
  if (!ids.some((i) => i.provider === provider)) throw new SignInError('That sign-in method is not connected.');
  if (!user.password_hash && ids.length <= 1)
    throw new SignInError('This is your only way to sign in. Set a password or connect another method first.');
  await query('delete from auth_identities where user_id = $1 and provider = $2', [user.id, provider]);
}

// ---------------- Email links (reset / verify) ----------------

const TTL = { reset: 60 * 60_000, verify: 3 * 24 * 60 * 60_000 } as const;

async function createEmailToken(user: User, purpose: 'reset' | 'verify') {
  const raw = randomToken(32);
  // Only the newest link of each kind works.
  await query('update email_tokens set used_at = now() where user_id = $1 and purpose = $2 and used_at is null', [user.id, purpose]);
  await query('insert into email_tokens(token_hash, user_id, purpose, email, expires_at) values ($1, $2, $3, $4, $5)', [
    sha256(raw),
    user.id,
    purpose,
    user.email,
    new Date(Date.now() + TTL[purpose]),
  ]);
  return raw;
}

/** Validates a link without using it up (to show the reset form). */
export const peekEmailToken = (raw: string, purpose: 'reset' | 'verify') =>
  one<{ user_id: string; email: string }>(
    `select t.user_id, t.email from email_tokens t join users u on u.id = t.user_id
      where t.token_hash = $1 and t.purpose = $2 and t.used_at is null and t.expires_at > now() and lower(u.email) = lower(t.email)`,
    [sha256(raw), purpose],
  );

/** Uses up a link. Returns the user it belongs to, or null if it's invalid, used or expired. */
export const consumeEmailToken = (raw: string, purpose: 'reset' | 'verify') =>
  one<{ user_id: string; email: string }>(
    `update email_tokens t set used_at = now() from users u
      where t.token_hash = $1 and t.purpose = $2 and t.used_at is null and t.expires_at > now()
        and u.id = t.user_id and lower(u.email) = lower(t.email)
      returning t.user_id, t.email`,
    [sha256(raw), purpose],
  );

export async function sendPasswordResetEmail(user: User) {
  const raw = await createEmailToken(user, 'reset');
  await sendEmail({
    to: user.email,
    subject: `Reset your ${config.company.name} password`,
    lines: [
      'We received a request to reset the password for your account.',
      'The link works once and expires in 1 hour. If you didn’t ask for this, you can ignore this email; your password won’t change.',
    ],
    button: { label: 'Choose a new password', url: `${config.baseUrl}/reset?token=${raw}` },
  });
}

export async function sendVerificationEmail(user: User) {
  const raw = await createEmailToken(user, 'verify');
  await sendEmail({
    to: user.email,
    subject: `Confirm your email for ${config.company.name}`,
    lines: ['Confirm this is your email address so we can send you billing and security notices.', 'The link expires in 3 days.'],
    button: { label: 'Confirm email', url: `${config.baseUrl}/verify?token=${raw}` },
  });
}
