import type { CallFilters } from './types.ts';

/** React Query keys, one place so invalidation stays consistent. */
export const keys = {
  me: ['me'] as const,
  meta: ['meta'] as const,
  tools: ['tools'] as const,
  deletion: (code: string) => ['data-deletion', code] as const,
  dashboard: ['dashboard'] as const,
  accounts: ['accounts'] as const,
  platforms: ['platforms'] as const,
  platform: (key: string) => ['platforms', key] as const,
  activity: (f: CallFilters) => ['activity', f] as const,
  activityAll: ['activity'] as const,
  call: (id: string) => ['call', id] as const,
  billing: ['billing'] as const,
  account: ['account'] as const,
  resetToken: (token: string) => ['reset-token', token] as const,
  consent: (id: string) => ['consent', id] as const,
  admin: {
    all: ['admin'] as const,
    overview: ['admin', 'overview'] as const,
    users: (f: Record<string, string>) => ['admin', 'users', f] as const,
    user: (id: string) => ['admin', 'user', id] as const,
    connections: (f: Record<string, string>) => ['admin', 'connections', f] as const,
    usage: (days: number) => ['admin', 'usage', days] as const,
    calls: (f: CallFilters) => ['admin', 'calls', f] as const,
    call: (id: string) => ['admin', 'call', id] as const,
    billing: ['admin', 'billing'] as const,
    apps: ['admin', 'apps'] as const,
    system: ['admin', 'system'] as const,
  },
};
