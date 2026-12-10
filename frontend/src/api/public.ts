import { useQuery } from '@tanstack/react-query';
import { DEFAULT_META } from '../lib/site.ts';
import { api, isApiError, seg } from './client.ts';
import { keys } from './keys.ts';
import type { DeletionStatus, Meta, ToolList } from './types.ts';

const HOUR = 60 * 60_000;

/**
 * Site metadata. Pre-rendered pages and the first client render use the build-time defaults (placeholder), so
 * hydration matches; the live values replace them as soon as the request returns.
 */
export function useMeta(): Meta {
  const { data } = useQuery({
    queryKey: keys.meta,
    queryFn: () => api.get<Meta>('/meta'),
    staleTime: HOUR,
    placeholderData: DEFAULT_META,
  });
  return data ?? DEFAULT_META;
}

const NO_TOOLS: ToolList = { meta: [], google: [] };

export function useTools(): ToolList {
  const { data } = useQuery({
    queryKey: keys.tools,
    queryFn: () => api.get<ToolList>('/tools'),
    staleTime: HOUR,
    placeholderData: NO_TOOLS,
  });
  return data ?? NO_TOOLS;
}

/** Status of a Meta data-deletion request; resolves to null when the code is unknown. */
export function useDeletionStatus(code: string | null) {
  return useQuery({
    queryKey: keys.deletion(code ?? ''),
    enabled: Boolean(code),
    queryFn: async () => {
      try {
        return await api.get<DeletionStatus>(`/data-deletion/${seg(code ?? '')}`);
      } catch (e) {
        if (isApiError(e, 404)) return null;
        throw e;
      }
    },
  });
}
