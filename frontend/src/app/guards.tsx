import type { ReactNode } from 'react';
import { Navigate, useLocation } from 'react-router';
import { useMe } from '../api/auth.ts';
import type { User } from '../api/types.ts';
import { Loading } from '../components/QueryState.tsx';
import { NotFoundPage } from './NotFoundPage.tsx';

/** Signed-in pages: visitors are sent to /login?next=<this page>. */
export function RequireUser({ children }: { children: (user: User) => ReactNode }) {
  const me = useMe();
  const { pathname, search } = useLocation();
  if (me.data === undefined) return <Loading />;
  if (me.data === null) return <Navigate replace to={`/login?next=${encodeURIComponent(pathname + search)}`} />;
  return <>{children(me.data)}</>;
}

/** Admin pages look like any unknown page (404) to everyone else. */
export function RequireAdmin({ user, children }: { user: User; children: ReactNode }) {
  return user.isAdmin ? <>{children}</> : <NotFoundPage />;
}
