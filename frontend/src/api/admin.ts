import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, seg } from './client.ts';
import { keys } from './keys.ts';
import type {
  AdminActionInput,
  AdminApps,
  AdminBilling,
  AdminConnections,
  AdminOverview,
  AdminSystem,
  AdminUsage,
  AdminUserDetail,
  AdminUsers,
  CallDetail,
  CallFilters,
  CallList,
} from './types.ts';

/** Admin data changes all the time but is expensive to compute: refresh on focus, not more often. */
const STALE = 30_000;

export const useAdminOverview = () =>
  useQuery({ queryKey: keys.admin.overview, queryFn: () => api.get<AdminOverview>('/admin/overview'), staleTime: STALE });

export const useAdminUsers = (f: Record<string, string>) =>
  useQuery({
    queryKey: keys.admin.users(f),
    queryFn: () => api.get<AdminUsers>('/admin/users', f),
    staleTime: STALE,
    placeholderData: keepPreviousData,
  });

export const useAdminUser = (id: string) =>
  useQuery({ queryKey: keys.admin.user(id), queryFn: () => api.get<AdminUserDetail>(`/admin/users/${seg(id)}`), staleTime: STALE });

export const useAdminConnections = (f: Record<string, string>) =>
  useQuery({
    queryKey: keys.admin.connections(f),
    queryFn: () => api.get<AdminConnections>('/admin/connections', f),
    staleTime: STALE,
    placeholderData: keepPreviousData,
  });

export const useAdminUsage = (days: number) =>
  useQuery({
    queryKey: keys.admin.usage(days),
    queryFn: () => api.get<AdminUsage>('/admin/usage', { days }),
    staleTime: STALE,
    placeholderData: keepPreviousData,
  });

export const useAdminCalls = (f: CallFilters) =>
  useQuery({
    queryKey: keys.admin.calls(f),
    queryFn: () => api.get<CallList>('/admin/calls', { ...f }),
    staleTime: 15_000,
    placeholderData: keepPreviousData,
  });

export const useAdminCall = (id: string) =>
  useQuery({ queryKey: keys.admin.call(id), queryFn: () => api.get<CallDetail>(`/admin/calls/${seg(id)}`), staleTime: Infinity });

export const useAdminBilling = () =>
  useQuery({ queryKey: keys.admin.billing, queryFn: () => api.get<AdminBilling>('/admin/billing'), staleTime: STALE });

export const useAdminApps = () =>
  useQuery({ queryKey: keys.admin.apps, queryFn: () => api.get<AdminApps>('/admin/apps'), staleTime: STALE });

export const useAdminSystem = () =>
  useQuery({ queryKey: keys.admin.system, queryFn: () => api.get<AdminSystem>('/admin/system'), staleTime: STALE });

/** Runs one audited admin action; every admin view is refreshed afterwards. */
export function useAdminAction(userId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (input: AdminActionInput) => api.post<{ message: string }>(`/admin/users/${seg(userId)}/actions`, input),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.admin.all }),
  });
}
