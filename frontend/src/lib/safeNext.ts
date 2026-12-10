/**
 * Redirect targets taken from the URL must be same-site relative paths: "/x", never "//host", "/\host",
 * "https://…" or anything with whitespace. Everything else falls back to the dashboard.
 */
export const safeNext = (v: unknown, fallback = '/dashboard'): string =>
  typeof v === 'string' && /^\/(?!\/)[^\s\\]*$/.test(v) ? v : fallback;

/** Paths served by the backend (OAuth redirects, MCP OAuth server…), which need a full page load. */
const BACKEND_PREFIXES = [
  '/api/',
  '/auth/',
  '/connect/',
  '/oauth/meta',
  '/oauth/google',
  '/mcp',
  '/.well-known/',
  '/register',
  '/authorize',
  '/token',
  '/revoke',
  '/webhooks/',
  '/meta/',
  '/health',
];

export const isSpaPath = (path: string) => !BACKEND_PREFIXES.some((p) => path.startsWith(p));
