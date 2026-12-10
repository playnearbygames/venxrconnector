import { errorMessage } from '../../api/client.ts';
import { useDisconnect, useRefreshConnection } from '../../api/dashboard.ts';
import type { ConnectorPlatform } from '../../api/types.ts';
import { Button, ButtonAnchor } from '../../components/Button.tsx';
import { Icon } from '../../components/Icon.tsx';
import { plural } from '../../lib/format.ts';
import { useNotify } from '../../lib/notify.ts';

/**
 * Connect / Reconnect, refresh accounts and disconnect. Sign-in platforms go to /connect/{key} (a full page
 * redirect to the platform); form platforms call `onOpenForm` to show <ConnectForm>.
 */
export function ConnectionActions({ p, onOpenForm }: { p: ConnectorPlatform; onOpenForm: () => void }) {
  const refresh = useRefreshConnection();
  const disconnect = useDisconnect();
  const notify = useNotify();
  const conn = p.connection;
  const label = conn ? 'Reconnect' : `Connect ${p.name}`;
  const variant = conn ? 'ghost' : 'primary';

  const onRefresh = () =>
    refresh.mutate(p.key, {
      onSuccess: ({ accounts }) => notify.ok(`${p.name}: ${accounts.length} ${plural(accounts.length, p.accountWord)} found`),
      onError: (e) => notify.err(errorMessage(e)),
    });
  const onDisconnect = () => {
    if (!window.confirm(`Disconnect ${p.name}? Your AI assistants will lose access to it.`)) return;
    disconnect.mutate(p.key, {
      onSuccess: () => notify.ok(`${p.name} disconnected`),
      onError: (e) => notify.err(errorMessage(e)),
    });
  };

  return (
    <div className="actions">
      {p.configured &&
        (p.connect === 'oauth' ? (
          <ButtonAnchor variant={variant} size="sm" href={`/connect/${p.key}`}>
            <Icon name="link" size={14} /> {label}
          </ButtonAnchor>
        ) : (
          <Button variant={variant} size="sm" onClick={onOpenForm}>
            <Icon name="key" size={14} /> {label}
          </Button>
        ))}
      {conn && (
        <>
          <Button variant="ghost" size="sm" disabled={refresh.isPending} onClick={onRefresh}>
            <Icon name="refresh" size={14} /> Refresh {p.accountWord}s
          </Button>
          <Button variant="danger" size="sm" disabled={disconnect.isPending} onClick={onDisconnect}>
            Disconnect
          </Button>
        </>
      )}
    </div>
  );
}
