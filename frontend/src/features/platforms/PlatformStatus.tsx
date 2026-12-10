import type { ConnectorPlatform } from '../../api/types.ts';
import { useUser } from '../../app/useUser.ts';
import { Badge } from '../../components/Badge.tsx';

/**
 * Connected / Needs reconnect / Not connected. A platform this server has no app keys for is "Coming soon" to
 * customers; admins see "Not set up", since it is ours to configure.
 */
export function PlatformStatus({ p }: { p: Pick<ConnectorPlatform, 'connection' | 'configured'> }) {
  const user = useUser();
  if (p.connection) {
    return p.connection.status === 'active' ? (
      <Badge tone="ok">Connected</Badge>
    ) : (
      <Badge tone="danger">Needs reconnect</Badge>
    );
  }
  if (p.configured) return <Badge>Not connected</Badge>;
  return user?.isAdmin ? <Badge tone="blocked">Not set up</Badge> : <Badge plain>Coming soon</Badge>;
}

/** Why a platform can't be connected yet, in the words the viewer should see. */
export function useUnavailableReason(p: Pick<ConnectorPlatform, 'name' | 'notConfiguredReason'>): string {
  const user = useUser();
  return user?.isAdmin
    ? `${p.notConfiguredReason ?? `${p.name} isn't set up on this server yet.`} Add its app keys to the server's environment.`
    : `${p.name} is coming soon. We're finishing the setup with ${p.name}; it will appear here ready to connect.`;
}
