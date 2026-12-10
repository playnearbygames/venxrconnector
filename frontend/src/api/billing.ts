import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { Interval, PlanId } from '../lib/plans.ts';
import { api } from './client.ts';
import { keys } from './keys.ts';
import type { BillingInfo, RedirectResponse, SyncResult } from './types.ts';

export const useBilling = (enabled = true) =>
  useQuery({ queryKey: keys.billing, queryFn: () => api.get<BillingInfo>('/billing'), staleTime: 30_000, enabled });

interface PlanChoice {
  plan: PlanId;
  interval: Interval;
}

/** Hosted checkout: the caller sends the browser to the returned URL. */
export const useCheckout = () =>
  useMutation({ mutationFn: (v: PlanChoice) => api.post<RedirectResponse>('/billing/checkout', v) });

export const usePortal = () => useMutation({ mutationFn: () => api.post<RedirectResponse>('/billing/portal') });

export function useChangePlan() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: PlanChoice) => api.post<RedirectResponse>('/billing/change', v),
    onSuccess: () => Promise.all([qc.invalidateQueries({ queryKey: keys.billing }), qc.invalidateQueries({ queryKey: keys.dashboard })]),
  });
}

/** After returning from checkout: pull the subscription now instead of waiting for the webhook. */
export function useSyncBilling() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<SyncResult>('/billing/sync'),
    onSettled: () => Promise.all([qc.invalidateQueries({ queryKey: keys.billing }), qc.invalidateQueries({ queryKey: keys.dashboard })]),
  });
}
