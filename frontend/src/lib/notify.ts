import { useCallback } from 'react';
import { useSearchParams } from 'react-router';

/**
 * Page messages travel in the URL as ?msg= / ?err= (the backend's OAuth redirects use the same), so they survive
 * redirects and reloads. <FlashFromQuery> shows them.
 */
export function useNotify() {
  const [, setParams] = useSearchParams();
  const show = useCallback(
    (kind: 'msg' | 'err', text: string) =>
      setParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          next.delete('msg');
          next.delete('err');
          next.set(kind, text);
          return next;
        },
        { replace: true },
      ),
    [setParams],
  );
  return {
    ok: useCallback((text: string) => show('msg', text), [show]),
    err: useCallback((text: string) => show('err', text), [show]),
  };
}

/** `path?msg=text`, for navigations that should show a message on arrival. */
export const withMsg = (path: string, text: string, kind: 'msg' | 'err' = 'msg') =>
  `${path}${path.includes('?') ? '&' : '?'}${kind}=${encodeURIComponent(text)}`;
