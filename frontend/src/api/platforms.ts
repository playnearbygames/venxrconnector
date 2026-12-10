import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { api, seg } from './client.ts';
import { keys } from './keys.ts';
import type { PlatformDetail, PlatformList } from './types.ts';

/**
 * The platforms served by backend/tools/connectors (everything but Meta and Google Ads). Connecting by sign-in
 * page is a plain link to /connect/{key}; refresh and disconnect use the shared hooks in dashboard.ts.
 */

/** Everything that shows a platform's connection or accounts. */
export const invalidatePlatforms = (qc: QueryClient) =>
  Promise.all([
    qc.invalidateQueries({ queryKey: keys.platforms }),
    qc.invalidateQueries({ queryKey: keys.dashboard }),
    qc.invalidateQueries({ queryKey: keys.accounts }),
  ]);

export const usePlatforms = () =>
  useQuery({ queryKey: keys.platforms, queryFn: () => api.get<PlatformList>('/platforms'), staleTime: 30_000 });

export const usePlatform = (key: string) =>
  useQuery({
    queryKey: keys.platform(key),
    queryFn: () => api.get<PlatformDetail>(`/platforms/${seg(key)}`),
    staleTime: 30_000,
  });

/** A pasted API token ({token}), or Shopify's store address and app keys ({shop, clientId, clientSecret}). */
export interface FormConnect {
  token?: string;
  shop?: string;
  clientId?: string;
  clientSecret?: string;
}

export function useConnectByForm(key: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: FormConnect) => api.post<{ message: string }>(`/platforms/${seg(key)}/token`, body),
    onSuccess: () => invalidatePlatforms(qc),
  });
}

/** Which of this platform's accounts the AI may use; the plan's limit counts every platform together. */
export function useSavePlatformAccounts(key: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (enabled: string[]) => api.put<PlatformDetail>(`/platforms/${seg(key)}/accounts`, { enabled }),
    onSuccess: (data) => {
      qc.setQueryData(keys.platform(key), data);
      return Promise.all([
        qc.invalidateQueries({ queryKey: keys.platforms, exact: true }),
        qc.invalidateQueries({ queryKey: keys.dashboard }),
        qc.invalidateQueries({ queryKey: keys.accounts }),
      ]);
    },
  });
}
