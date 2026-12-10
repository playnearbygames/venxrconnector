import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, isApiError, seg } from './client.ts';
import { keys } from './keys.ts';
import type { AccountSettings, ConsentRequest } from './types.ts';

export const useAccountSettings = () =>
  useQuery({ queryKey: keys.account, queryFn: () => api.get<AccountSettings>('/account'), staleTime: 30_000 });

/** Account mutations refresh both the settings page and the signed-in user (hasPassword, identities…). */
function useAccountMutation<V, R = void>(fn: (v: V) => Promise<R>) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSuccess: () => Promise.all([qc.invalidateQueries({ queryKey: keys.account }), qc.invalidateQueries({ queryKey: keys.me })]),
  });
}

export const useSetPassword = () =>
  useAccountMutation((v: { current?: string; password: string }) => api.post('/account/password', v));

export const useUnlinkIdentity = () => useAccountMutation((provider: string) => api.del(`/account/identities/${seg(provider)}`));

export const useRevokeOtherSessions = () =>
  useAccountMutation(() => api.post<{ revoked: number }>('/account/sessions/revoke-others'));

export function useDeleteAccount() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.del('/account'),
    onSuccess: () => {
      qc.removeQueries({ predicate: (q) => q.queryKey[0] !== 'meta' && q.queryKey[0] !== 'tools' });
      qc.setQueryData(keys.me, null);
    },
  });
}

/** A pending MCP OAuth request; null when it has expired (410) or doesn't exist. */
export function useConsentRequest(id: string) {
  return useQuery({
    queryKey: keys.consent(id),
    enabled: Boolean(id),
    retry: false,
    staleTime: Infinity,
    queryFn: async () => {
      try {
        return await api.get<ConsentRequest>(`/oauth/consent/${seg(id)}`);
      } catch (e) {
        if (isApiError(e, 410) || isApiError(e, 404)) return null;
        throw e;
      }
    },
  });
}

export const useConsentDecision = () =>
  useMutation({
    mutationFn: (v: { requestId: string; approve: boolean }) => api.post<{ redirect: string }>('/oauth/consent', v),
  });
