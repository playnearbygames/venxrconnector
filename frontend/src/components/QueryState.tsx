import type { ReactNode } from 'react';
import type { UseQueryResult } from '@tanstack/react-query';
import { errorMessage } from '../api/client.ts';
import { Flash } from './Flash.tsx';

/** Renders a query's data, or a quiet loading line / an error message while it isn't there. */
export function QueryState<T>({ query, children }: { query: UseQueryResult<T>; children: (data: T) => ReactNode }) {
  if (query.data !== undefined) return <>{children(query.data)}</>;
  if (query.isError) return <Flash kind="err">{errorMessage(query.error)}</Flash>;
  return <Loading />;
}

export function Loading() {
  return (
    <p className="loading small faint" role="status">
      Loading…
    </p>
  );
}
