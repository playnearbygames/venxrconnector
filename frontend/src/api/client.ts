/**
 * fetch wrapper for /api/v1: sends the session cookie, adds the CSRF header to state-changing requests and
 * turns `{"error": {"code", "message"}}` responses into ApiError.
 */

export const API_BASE = '/api/v1';
const CSRF_HEADER = { 'X-Requested-With': 'venxr' } as const;
const UNSAFE = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

export class ApiError extends Error {
  readonly code: string;
  readonly status: number;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

export const isApiError = (e: unknown, status?: number): e is ApiError =>
  e instanceof ApiError && (status === undefined || e.status === status);

/** Human-readable message for any thrown value. */
export const errorMessage = (e: unknown) =>
  e instanceof ApiError || e instanceof Error ? e.message : 'Something went wrong. Please try again.';

type Query = Record<string, string | number | undefined | null>;

/** Builds `path?query`, dropping empty values. Path segments must be encoded by the caller (see `seg`). */
export function apiUrl(path: string, query?: Query): string {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(query ?? {})) if (v !== undefined && v !== null && v !== '') qs.set(k, String(v));
  const s = qs.toString();
  return `${API_BASE}${path}${s ? `?${s}` : ''}`;
}

/** Encodes one path segment taken from user input or the URL. */
export const seg = (v: string) => encodeURIComponent(v);

async function parseError(res: Response): Promise<ApiError> {
  let code = `http_${res.status}`;
  let message = res.status >= 500 ? 'The server had a problem. Please try again.' : res.statusText || 'Request failed';
  try {
    const body = (await res.json()) as { error?: { code?: string; message?: string } };
    if (body.error?.code) code = body.error.code;
    if (body.error?.message) message = body.error.message;
  } catch {
    // Not JSON (proxy error page, empty body): keep the generic message.
  }
  return new ApiError(res.status, code, message);
}

export async function request<T>(method: string, path: string, opts: { query?: Query; body?: unknown } = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  if (UNSAFE.has(method)) Object.assign(headers, CSRF_HEADER);
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json';
  let res: Response;
  try {
    res = await fetch(apiUrl(path, opts.query), {
      method,
      headers,
      credentials: 'include',
      body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
    });
  } catch {
    throw new ApiError(0, 'network_error', 'Could not reach the server. Check your connection and try again.');
  }
  if (!res.ok) throw await parseError(res);
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

export const api = {
  get: <T>(path: string, query?: Query) => request<T>('GET', path, { query }),
  post: <T = void>(path: string, body?: unknown) => request<T>('POST', path, { body: body ?? {} }),
  put: <T = void>(path: string, body?: unknown) => request<T>('PUT', path, { body: body ?? {} }),
  del: <T = void>(path: string) => request<T>('DELETE', path),
};
