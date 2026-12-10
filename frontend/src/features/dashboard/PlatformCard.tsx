import type { ReactNode } from 'react';
import { useDisconnect, useRefreshConnection } from '../../api/dashboard.ts';
import { errorMessage } from '../../api/client.ts';
import type { Connection, CorePlatform } from '../../api/types.ts';
import { AccountStatusBadge, Badge } from '../../components/Badge.tsx';
import { Button, ButtonAnchor } from '../../components/Button.tsx';
import { Card, CardBody, CardHead } from '../../components/Card.tsx';
import { Empty, EmptyState } from '../../components/EmptyState.tsx';
import { Icon, type IconName } from '../../components/Icon.tsx';
import { daysUntil, fmtDate, plural, timeAgo } from '../../lib/format.ts';
import { useNotify } from '../../lib/notify.ts';

interface PlatformSpec {
  platform: CorePlatform;
  label: string;
  icon: IconName;
  /** Empty-state heading and description. */
  title: string;
  pitch: string;
  /** Small print under the connect button. */
  hint: ReactNode;
  missingEnv: string;
  accountWord: string;
  accountHeading: string;
  emptyAccounts: ReactNode;
  /** Meta tokens last ~60 days; Google refreshes itself. */
  expiryReconnectDays?: number;
}

export const PLATFORM_SPECS: Record<CorePlatform, PlatformSpec> = {
  meta: {
    platform: 'meta',
    label: 'Meta Ads',
    icon: 'megaphone',
    title: 'Connect your Meta ad accounts',
    pitch:
      'Sign in with Facebook and pick the businesses and ad accounts your AI assistant may use, including Business Manager and agency client accounts. It can read performance and, when you ask, create or edit campaigns, so only share accounts you want it to manage.',
    hint: (
      <>
        You can sign in with Facebook or a <b>Managed Meta Account</b> (work login). If you&apos;re already logged into
        personal Facebook, log out first or use a private window to pick a different account.
      </>
    ),
    missingEnv: 'META_APP_ID / META_APP_SECRET',
    accountWord: 'ad account',
    accountHeading: 'Ad account',
    emptyAccounts: (
      <>
        No ad accounts were shared with us. Click <b>Reconnect</b> and select your ad accounts in the Facebook dialog.
      </>
    ),
    expiryReconnectDays: 60,
  },
  google: {
    platform: 'google',
    label: 'Google Ads',
    icon: 'search',
    title: 'Connect your Google Ads accounts',
    pitch:
      'Sign in with Google and allow Google Ads access. We find every account you can reach, including client accounts under manager (MCC) accounts. Your AI can read performance and, when you approve, create or edit campaigns, keywords and ads.',
    hint: (
      <>
        Use the Google login that has access to your Google Ads accounts, and tick the <b>Google Ads</b> permission on
        the consent screen.
      </>
    ),
    missingEnv: 'GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET / GOOGLE_ADS_DEVELOPER_TOKEN',
    accountWord: 'account',
    accountHeading: 'Account',
    emptyAccounts: (
      <>
        No Google Ads accounts were found for this Google login. Make sure it has access in Google Ads, then click{' '}
        <b>Refresh accounts</b>.
      </>
    ),
  },
};

const connectUrl = (p: CorePlatform) => `/connect/${p}`;

function NotConnected({ spec, configured }: { spec: PlatformSpec; configured: boolean }) {
  return (
    <Card>
      <CardHead title={spec.label} icon={spec.icon} right={<Badge>Not connected</Badge>} />
      <EmptyState
        title={spec.title}
        action={
          configured ? (
            <>
              <ButtonAnchor size="lg" href={connectUrl(spec.platform)}>
                <Icon name="link" /> Connect {spec.label}
              </ButtonAnchor>
              <p className="small faint connect-hint">{spec.hint}</p>
            </>
          ) : (
            <>
              <ButtonAnchor size="lg">Connect {spec.label}</ButtonAnchor>
              <p className="small text-danger mt-12">The server is missing {spec.missingEnv}.</p>
            </>
          )
        }
      >
        {spec.pitch}
      </EmptyState>
    </Card>
  );
}

/** Whether the token still works, and how long it has left (Meta only). */
function connectionHealth(spec: PlatformSpec, conn: Connection) {
  const daysLeft = spec.expiryReconnectDays ? daysUntil(conn.tokenExpiresAt) : null;
  const needsReconnect = conn.status !== 'active' || (daysLeft !== null && daysLeft < 0);
  const expiringSoon = !needsReconnect && daysLeft !== null && daysLeft <= 7;
  return { daysLeft, needsReconnect, expiringSoon };
}

export function PlatformCard({ platform, conn, configured }: { platform: CorePlatform; conn: Connection | null; configured: boolean }) {
  const spec = PLATFORM_SPECS[platform];
  const refresh = useRefreshConnection();
  const disconnect = useDisconnect();
  const notify = useNotify();
  if (!conn) return <NotConnected spec={spec} configured={configured} />;

  const { daysLeft, needsReconnect, expiringSoon } = connectionHealth(spec, conn);
  const badge = needsReconnect ? (
    <Badge tone="danger">Needs reconnect</Badge>
  ) : expiringSoon ? (
    <Badge tone="warn">Expiring soon</Badge>
  ) : (
    <Badge tone="ok">Connected</Badge>
  );
  const onRefresh = () =>
    refresh.mutate(platform, {
      onSuccess: ({ accounts }) => notify.ok(`Ad accounts refreshed: ${accounts.length} found`),
      onError: (e) => notify.err(errorMessage(e)),
    });
  const onDisconnect = () => {
    if (!window.confirm(`Disconnect ${spec.label}? Your AI assistants will lose access to these campaigns.`)) return;
    disconnect.mutate(platform, {
      onSuccess: () => notify.ok(`${platform === 'meta' ? 'Meta' : 'Google'} Ads disconnected`),
      onError: (e) => notify.err(errorMessage(e)),
    });
  };

  return (
    <Card>
      <CardHead title={spec.label} icon={spec.icon} right={badge} />
      <CardBody>
        {needsReconnect && (
          <div className="note note-danger note-block">
            <Icon name="alert" />
            <span>
              {spec.label} access stopped working{conn.lastError ? `: ${conn.lastError}` : ''}. Reconnect to keep your AI
              connected.
            </span>
          </div>
        )}
        {expiringSoon && daysLeft !== null && (
          <div className="note note-block">
            <Icon name="alert" />
            <span>
              {spec.label} access expires in {daysLeft} {plural(daysLeft, 'day')}. Reconnect to extend it for another{' '}
              {spec.expiryReconnectDays} days.
            </span>
          </div>
        )}
        <div className="meta-line">
          <span>
            Connected as <b>{conn.accountName ?? 'user'}</b>
          </span>
          <span>
            <b>{conn.accounts.length}</b> {plural(conn.accounts.length, spec.accountWord)}
          </span>
          {daysLeft !== null && daysLeft >= 0 && (
            <span>
              Access valid until <b>{fmtDate(conn.tokenExpiresAt)}</b>
            </span>
          )}
        </div>
        {conn.accounts.length ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>{spec.accountHeading}</th>
                  <th className="hide-sm">ID</th>
                  <th>Currency</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {conn.accounts.map((a) => (
                  <tr key={a.id}>
                    <td>
                      <b>{a.name}</b>
                      {a.business && <div className="small faint">{a.business}</div>}
                    </td>
                    <td className="mono small muted hide-sm">{a.id}</td>
                    <td>{a.currency || '—'}</td>
                    <td>
                      <AccountStatusBadge status={a.status} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty>{spec.emptyAccounts}</Empty>
        )}
        <div className="actions card-actions">
          <Button variant="ghost" size="sm" disabled={refresh.isPending} onClick={onRefresh}>
            <Icon name="refresh" size={14} /> Refresh accounts
          </Button>
          <ButtonAnchor variant="ghost" size="sm" href={connectUrl(platform)}>
            <Icon name="link" size={14} /> Reconnect
          </ButtonAnchor>
          <Button variant="danger" size="sm" disabled={disconnect.isPending} onClick={onDisconnect}>
            Disconnect
          </Button>
          <span className="small faint synced">Accounts synced {timeAgo(conn.syncedAt)}</span>
        </div>
      </CardBody>
    </Card>
  );
}
