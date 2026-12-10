import { useCallback, useEffect } from 'react';
import { useNavigate } from 'react-router';
import { useMe } from '../../api/auth.ts';
import { isSpaPath, safeNext } from '../../lib/safeNext.ts';

/** Goes to a validated same-site path: client-side for app pages, a full load for backend routes (/authorize…). */
export function useGoTo() {
  const navigate = useNavigate();
  return useCallback(
    (target: unknown, fallback = '/dashboard') => {
      const path = safeNext(target, fallback);
      if (isSpaPath(path)) navigate(path, { replace: true });
      else window.location.assign(path);
    },
    [navigate],
  );
}

/** Signed-in visitors of /login and /signup (including right after logging in) go straight on to ?next. */
export function useRedirectIfSignedIn(next: string) {
  const me = useMe();
  const goTo = useGoTo();
  useEffect(() => {
    if (me.data) goTo(next);
  }, [me.data, next, goTo]);
}
