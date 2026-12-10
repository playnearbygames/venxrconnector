import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, isApiError, seg } from './client.ts';
import { keys } from './keys.ts';
import type { User } from './types.ts';

/** The signed-in user, or null when signed out (a 401 is not an error here). */
export function useMe() {
  return useQuery({
    queryKey: keys.me,
    queryFn: async () => {
      try {
        return await api.get<User>('/auth/me');
      } catch (e) {
        if (isApiError(e, 401)) return null;
        throw e;
      }
    },
    staleTime: 5 * 60_000,
    retry: false,
  });
}

interface Credentials {
  email: string;
  password: string;
}

/** Mutations that sign someone in store the returned user, so guards and the header update at once. */
function useSignIn<V>(fn: (v: V) => Promise<User>) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSuccess: (user) => {
      qc.removeQueries({ predicate: (q) => q.queryKey[0] !== 'meta' && q.queryKey[0] !== 'tools' });
      qc.setQueryData(keys.me, user);
    },
  });
}

export const useLogin = () => useSignIn((v: Credentials) => api.post<User>('/auth/login', v));
export const useSignup = () => useSignIn((v: Credentials) => api.post<User>('/auth/signup', v));
export const useResetPassword = () =>
  useSignIn((v: { token: string; password: string }) => api.post<User>('/auth/reset', v));

export function useLogout() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post('/auth/logout'),
    onSuccess: () => {
      qc.removeQueries({ predicate: (q) => q.queryKey[0] !== 'meta' && q.queryKey[0] !== 'tools' });
      qc.setQueryData(keys.me, null);
    },
  });
}

export const useForgotPassword = () => useMutation({ mutationFn: (email: string) => api.post('/auth/forgot', { email }) });

/** Email behind a reset token; null when the link has expired (410). */
export function useResetToken(token: string) {
  return useQuery({
    queryKey: keys.resetToken(token),
    enabled: Boolean(token),
    retry: false,
    staleTime: Infinity,
    queryFn: async () => {
      try {
        return await api.get<{ email: string }>(`/auth/reset/${seg(token)}`);
      } catch (e) {
        if (isApiError(e, 410) || isApiError(e, 404)) return null;
        throw e;
      }
    },
  });
}

export function useVerifyEmail() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (token: string) => api.post('/auth/verify', { token }),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.me }),
  });
}

export const useResendVerification = () => useMutation({ mutationFn: () => api.post('/auth/verify/resend') });
