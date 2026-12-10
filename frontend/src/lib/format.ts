/** Formatting helpers shared by every page (dates are shown in UTC, as the backend stores them). */

type DateLike = string | number | Date | null | undefined;

export const fmtDateTime = (d: DateLike) =>
  d
    ? new Date(d).toLocaleString('en-GB', {
        day: 'numeric',
        month: 'short',
        hour: '2-digit',
        minute: '2-digit',
        timeZone: 'UTC',
      }) + ' UTC'
    : '—';

export const fmtDate = (d: DateLike) =>
  d ? new Date(d).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' }) : '—';

export function timeAgo(d: DateLike, now = Date.now()): string {
  if (!d) return 'never';
  const s = Math.round((now - new Date(d).getTime()) / 1000);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

/** Whole days from now until `d` (negative when it's in the past), or null without a date. */
export const daysUntil = (d: DateLike, now = Date.now()) =>
  d ? Math.floor((new Date(d).getTime() - now) / 86_400_000) : null;

export const num = (v: number | null | undefined) => (v ?? 0).toLocaleString('en-US');
export const usd = (v: number) => `$${Math.round(v).toLocaleString('en-US')}`;
export const pct = (a: number, b: number) => (b ? `${Math.round((a / b) * 100)}%` : '—');
export const plural = (n: number, word: string, many = `${word}s`) => (n === 1 ? word : many);

/** Turns a user-agent into a friendly client name. */
export function clientName(ua: string | null | undefined): string {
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

/** The client shown for a call: the OAuth app name when there is one, otherwise from the user-agent. */
export const whoCalled = (c: { authKind: string | null; oauthClient: string | null; clientUserAgent: string | null }) =>
  c.authKind === 'oauth' && c.oauthClient ? c.oauthClient : clientName(c.clientUserAgent);

export const platformName = (p: string | null | undefined) =>
  p === 'google' ? 'Google Ads' : p === 'meta' ? 'Meta' : (p ?? '—');
