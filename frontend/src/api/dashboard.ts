import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, seg } from './client.ts';
import { keys } from './keys.ts';
import { invalidatePlatforms } from './platforms.ts';
import type { AccountsResponse, CallDetail, CallFilters, CallList, Dashboard, Platform } from './types.ts';

/** Everything the overview shows, in one request (no waterfall). */
export const useDashboard = () =>
  useQuery({ queryKey: keys.dashboard, queryFn: () => api.get<Dashboard>('/dashboard'), staleTime: 30_000 });

export function useRegenerateLink() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<{ privateLink: string }>('/mcp-link/regenerate'),
    onSuccess: ({ privateLink }) =>
      qc.setQueryData<Dashboard>(keys.dashboard, (d) => (d ? { ...d, privateLink } : d)),
  });
}

export function useRefreshConnection() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (platform: Platform) => api.post<{ accounts: unknown[] }>(`/connections/${seg(platform)}/refresh`),
    onSettled: () => invalidatePlatforms(qc),
  });
}

export function useDisconnect() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (platform: Platform) => api.del(`/connections/${seg(platform)}`),
    onSuccess: () => invalidatePlatforms(qc),
  });
}

export function useRevokeApp() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (clientId: string) => api.del(`/oauth-apps/${seg(clientId)}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.dashboard }),
  });
}

export const useAccounts = () =>
  useQuery({ queryKey: keys.accounts, queryFn: () => api.get<AccountsResponse>('/accounts'), staleTime: 30_000 });

export function useSaveAccounts() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (enabled: string[]) => api.put<AccountsResponse>('/accounts', { enabled }),
    onSuccess: (data) => {
      qc.setQueryData(keys.accounts, data);
      return qc.invalidateQueries({ queryKey: keys.dashboard });
    },
  });
}

export const useActivity = (f: CallFilters) =>
  useQuery({
    queryKey: keys.activity(f),
    queryFn: () => api.get<CallList>('/activity', { ...f }),
    staleTime: 15_000,
    placeholderData: keepPreviousData,
  });

/** One call's full trace. Calls never change once written. */
export const useCall = (id: string) =>
  useQuery({ queryKey: keys.call(id), queryFn: () => api.get<CallDetail>(`/activity/${seg(id)}`), staleTime: Infinity });
