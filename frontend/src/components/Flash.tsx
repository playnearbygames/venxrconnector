import type { ReactNode } from 'react';
import { useSearchParams } from 'react-router';
import { useIsClient } from '../lib/useIsClient.ts';
import { Icon } from './Icon.tsx';

export function Flash({ kind, children, onDismiss }: { kind: 'ok' | 'err'; children: ReactNode; onDismiss?: () => void }) {
  return (
    <div className={`flash ${kind}`} role={kind === 'err' ? 'alert' : 'status'}>
      <Icon name={kind === 'ok' ? 'check' : 'alert'} />
      <span>{children}</span>
      {onDismiss && (
        <button type="button" aria-label="Dismiss" onClick={onDismiss}>
          <Icon name="x" size={14} />
        </button>
      )}
    </div>
  );
}

/** Shows ?err= and ?msg= from the URL (as plain text) and removes them when dismissed. */
export function FlashFromQuery() {
  const [params, setParams] = useSearchParams();
  const isClient = useIsClient();
  if (!isClient) return null;
  const err = params.get('err')?.slice(0, 500);
  const msg = params.get('msg')?.slice(0, 500);
  if (!err && !msg) return null;
  const dismiss = (key: 'err' | 'msg') => () =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.delete(key);
        return next;
      },
      { replace: true },
    );
  return (
    <div className="container">
      {err && (
        <Flash kind="err" onDismiss={dismiss('err')}>
          {err}
        </Flash>
      )}
      {msg && (
        <Flash kind="ok" onDismiss={dismiss('msg')}>
          {msg}
        </Flash>
      )}
    </div>
  );
}
