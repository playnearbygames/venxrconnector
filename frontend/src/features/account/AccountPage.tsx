import { useState, type FormEvent, type ReactNode } from 'react';
import { Link } from 'react-router';
import {
  useAccountSettings,
  useRevokeOtherSessions,
  useSetPassword,
  useUnlinkIdentity,
} from '../../api/account.ts';
import { useResendVerification } from '../../api/auth.ts';
import { errorMessage } from '../../api/client.ts';
import { useMeta } from '../../api/public.ts';
import type { AccountSettings } from '../../api/types.ts';
import { Badge } from '../../components/Badge.tsx';
import { BrandIcon } from '../../components/BrandIcon.tsx';
import { Button, ButtonAnchor } from '../../components/Button.tsx';
import { Card, CardBody, CardHead, CardTitle } from '../../components/Card.tsx';
import { PasswordField } from '../../components/Field.tsx';
import { Icon, type IconName } from '../../components/Icon.tsx';
import { PageHead } from '../../components/PageHead.tsx';
import { QueryState } from '../../components/QueryState.tsx';
import { fmtDate, plural, timeAgo } from '../../lib/format.ts';
import { useHead } from '../../lib/head.tsx';
import { useNotify } from '../../lib/notify.ts';
import { providerLogo, socialStartUrl } from '../auth/SocialButtons.tsx';
import { DeleteAccountCard } from './DeleteAccountCard.tsx';

/** Social sign-in providers in the order the old site listed them. */
const PROVIDER_ORDER = ['google', 'github', 'microsoft', 'facebook', 'linkedin'];
const PROVIDER_LABEL: Record<string, string> = {
  google: 'Google',
  github: 'GitHub',
  microsoft: 'Microsoft',
  facebook: 'Facebook',
  linkedin: 'LinkedIn',
};
const HERE = '/dashboard/account';

function Kv({ icon, children }: { icon: IconName; children: ReactNode }) {
  return (
    <div>
      <span className="i">
        <Icon name={icon} size={14} />
      </span>
      <span>{children}</span>
    </div>
  );
}

function ProfileCard({ user }: { user: AccountSettings['user'] }) {
  const resend = useResendVerification();
  const notify = useNotify();
  return (
    <Card>
      <CardHead title="Profile" />
      <CardBody>
        <div className="kv">
          <Kv icon="chat">
            Email: <b>{user.email}</b>{' '}
            {user.emailVerified ? <Badge tone="ok">confirmed</Badge> : <Badge tone="warn">not confirmed</Badge>}
          </Kv>
          {user.name && (
            <Kv icon="key">
              Name: <b>{user.name}</b>
            </Kv>
          )}
          <Kv icon="check">Member since {fmtDate(user.createdAt)}</Kv>
        </div>
        {!user.emailVerified && (
          <Button
            variant="ghost"
            size="sm"
            className="mt-12"
            disabled={resend.isPending}
            onClick={() =>
              resend.mutate(undefined, {
                onSuccess: () => notify.ok(`We sent a confirmation link to ${user.email}.`),
                onError: (e) => notify.err(errorMessage(e)),
              })
            }
          >
            Send confirmation email
          </Button>
        )}
      </CardBody>
    </Card>
  );
}

function SignInMethods({ data }: { data: AccountSettings }) {
  const unlink = useUnlinkIdentity();
  const notify = useNotify();
  const { user, identities, providers } = data;
  const methods = (user.hasPassword ? 1 : 0) + identities.length;
  const label = (id: string) => providers.find((p) => p.id === id)?.label ?? PROVIDER_LABEL[id] ?? id;
  const ids = [
    ...PROVIDER_ORDER,
    ...[...providers.map((p) => p.id), ...identities.map((i) => i.provider)].filter((id) => !PROVIDER_ORDER.includes(id)),
  ].filter((id, i, all) => all.indexOf(id) === i);
  const rows = ids.filter((id) => identities.some((i) => i.provider === id) || providers.some((p) => p.id === id));

  const onRemove = (id: string) => {
    if (!window.confirm(`Remove ${label(id)} sign-in?`)) return;
    unlink.mutate(id, {
      onSuccess: () => notify.ok(`${label(id)} sign-in removed.`),
      onError: (e) => notify.err(errorMessage(e)),
    });
  };

  return (
    <Card>
      <CardHead title="Sign-in methods" right={<span className="small faint">{methods} active</span>} />
      <CardBody style={{ paddingTop: 6 }}>
        <div className="row-item">
          <span className="method">
            <Icon name="lock" size={18} />
            <span>
              <b>Email and password</b>
              <span className="small faint">{user.hasPassword ? 'Password set' : 'No password yet'}</span>
            </span>
          </span>
          <span className="small faint">{user.hasPassword ? '' : 'Set one below'}</span>
        </div>
        {rows.length ? (
          rows.map((id) => {
            const i = identities.find((x) => x.provider === id);
            const logo = providerLogo(id);
            return (
              <div className="row-item" key={id}>
                <span className="method">
                  {logo ? <BrandIcon name={logo} size={18} /> : <Icon name="key" size={18} />}
                  <span>
                    <b>{label(id)}</b>
                    <span className="small faint">
                      {i ? `${i.email ?? 'connected'} · last used ${timeAgo(i.lastLoginAt)}` : 'Not connected'}
                    </span>
                  </span>
                </span>
                {i ? (
                  methods <= 1 ? (
                    <span className="small faint">Only sign-in method</span>
                  ) : (
                    <Button variant="danger" size="sm" disabled={unlink.isPending} onClick={() => onRemove(id)}>
                      Remove
                    </Button>
                  )
                ) : (
                  <ButtonAnchor variant="ghost" size="sm" href={socialStartUrl(id, HERE, 'link')}>
                    Connect
                  </ButtonAnchor>
                )}
              </div>
            );
          })
        ) : (
          <p className="small faint">Social sign-in isn&apos;t configured on this server.</p>
        )}
      </CardBody>
    </Card>
  );
}

function PasswordCard({ email, hasPassword }: { email: string; hasPassword: boolean }) {
  const setPassword = useSetPassword();
  const notify = useNotify();
  const [current, setCurrent] = useState('');
  const [password, setNew] = useState('');
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    setPassword.mutate(hasPassword ? { current, password } : { password }, {
      onSuccess: () => {
        setCurrent('');
        setNew('');
        notify.ok(
          hasPassword
            ? 'Password changed. Other browsers were signed out.'
            : 'Password set. You can now log in with your email too.',
        );
      },
      onError: (err) => notify.err(errorMessage(err)),
    });
  };
  return (
    <Card>
      <CardHead title={hasPassword ? 'Change password' : 'Set a password'} />
      <CardBody>
        <form className="pw-form" onSubmit={onSubmit}>
          {hasPassword ? (
            <PasswordField
              id="current"
              label="Current password"
              labelClassName="mt-0"
              required
              autoComplete="current-password"
              value={current}
              onChange={(e) => setCurrent(e.target.value)}
            />
          ) : (
            <p className="small muted" style={{ marginBottom: 4 }}>
              Add a password so you can also log in with your email.
            </p>
          )}
          <PasswordField
            id="password"
            label="New password"
            required
            minLength={8}
            autoComplete="new-password"
            placeholder="At least 8 characters"
            value={password}
            onChange={(e) => setNew(e.target.value)}
          />
          <Button type="submit" size="sm" className="mt-14" disabled={setPassword.isPending}>
            {hasPassword ? 'Change password' : 'Set password'}
          </Button>
        </form>
        {hasPassword && (
          <p className="small faint mt-10">
            Forgot it? <Link to={`/forgot?email=${encodeURIComponent(email)}`}>Get a reset link</Link>.
          </p>
        )}
      </CardBody>
    </Card>
  );
}

function SessionsCard({ sessions }: { sessions: number }) {
  const revoke = useRevokeOtherSessions();
  const notify = useNotify();
  const onRevoke = () => {
    if (!window.confirm('Sign out of every other browser?')) return;
    revoke.mutate(undefined, {
      onSuccess: ({ revoked }) => notify.ok(`Signed out of ${revoked} other ${plural(revoked, 'browser')}.`),
      onError: (e) => notify.err(errorMessage(e)),
    });
  };
  return (
    <Card pad>
      <CardTitle className="mb-6">Sessions</CardTitle>
      <p className="small muted mb-12">
        You&apos;re signed in on {sessions} {plural(sessions, 'browser')}.
      </p>
      <Button variant="ghost" size="sm" disabled={revoke.isPending} onClick={onRevoke}>
        Sign out other browsers
      </Button>
    </Card>
  );
}

function Account({ data }: { data: AccountSettings }) {
  const { user } = data;
  return (
    <div className="dash mt-12">
      <div className="col">
        <ProfileCard user={user} />
        <SignInMethods data={data} />
        <PasswordCard email={user.email} hasPassword={user.hasPassword} />
      </div>
      <aside className="col">
        <SessionsCard sessions={data.sessions} />
        <DeleteAccountCard email={user.email} />
      </aside>
    </div>
  );
}

/** /dashboard/account: profile, sign-in methods, password, sessions and account deletion. */
export default function AccountPage() {
  const { brand } = useMeta();
  useHead(`Account · ${brand}`);
  const account = useAccountSettings();
  return (
    <div className="container pb-40">
      <PageHead title="Account" sub="Your sign-in methods, password and security." />
      <QueryState query={account}>{(d) => <Account data={d} />}</QueryState>
    </div>
  );
}
