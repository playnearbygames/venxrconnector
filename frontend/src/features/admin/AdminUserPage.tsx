import type { FormEvent } from 'react';
import { Link, useNavigate, useParams } from 'react-router';
import { useAdminAction, useAdminUser } from '../../api/admin.ts';
import { errorMessage } from '../../api/client.ts';
import { useMeta } from '../../api/public.ts';
import type { AdminActionInput, AdminUserConnection, AdminUserDetail } from '../../api/types.ts';
import { useUser } from '../../app/useUser.ts';
import { Badge, StatusBadge } from '../../components/Badge.tsx';
import { Button, type ButtonLook } from '../../components/Button.tsx';
import { Card, CardBody, CardHead } from '../../components/Card.tsx';
import { EmptyRow } from '../../components/EmptyState.tsx';
import { Flash } from '../../components/Flash.tsx';
import { Icon } from '../../components/Icon.tsx';
import { QueryState } from '../../components/QueryState.tsx';
import { daysUntil, fmtDate, fmtDateTime, num, timeAgo } from '../../lib/format.ts';
import { useNotify, withMsg } from '../../lib/notify.ts';
import { AdminShell } from './AdminShell.tsx';
import { usePlatformNames } from '../calls/filters.tsx';
import { ActionText, HBar, Kpi, PlanBadge, PlatformBadge, StackedBars, usePlanName } from './shared.tsx';

const CALL_SERIES = [
  { key: 'success', label: 'Success', cls: 's-ok' },
  { key: 'error', label: 'Error', cls: 's-err' },
  { key: 'blocked', label: 'Blocked', cls: 's-warn' },
] as const;

/** Runs admin actions on one user: optional browser confirm, then a message (or a deleted user's way out). */
function useRunAction(userId: string) {
  const act = useAdminAction(userId);
  const notify = useNotify();
  const navigate = useNavigate();
  const run = (input: AdminActionInput, confirmText?: string, onDone?: () => void) => {
    if (confirmText && !window.confirm(confirmText)) return;
    act.mutate(input, {
      onSuccess: (r) => {
        if (input.action === 'delete_user') {
          navigate(withMsg('/admin/users', r.message));
          return;
        }
        notify.ok(r.message);
        onDone?.();
      },
      onError: (e) => notify.err(errorMessage(e)),
    });
  };
  return { run, busy: act.isPending };
}

type Run = ReturnType<typeof useRunAction>;

/** One-click admin action (the legacy `actionForm`). */
function ActionButton({
  act,
  input,
  label,
  confirm,
  variant = 'ghost',
}: {
  act: Run;
  input: AdminActionInput;
  label: string;
  confirm?: string;
  variant?: ButtonLook['variant'];
}) {
  return (
    <Button size="sm" variant={variant} disabled={act.busy} onClick={() => act.run(input, confirm)}>
      {label}
    </Button>
  );
}

const fieldsOf = (e: FormEvent<HTMLFormElement>) =>
  Object.fromEntries([...new FormData(e.currentTarget)].map(([k, v]) => [k, String(v)]));

function ConnectionCard({
  c,
  email,
  locked,
  act,
}: {
  c: AdminUserConnection;
  email: string;
  locked: boolean;
  act: Run;
}) {
  const { name } = usePlatformNames();
  const days = daysUntil(c.tokenExpiresAt);
  return (
    <Card>
      <CardHead
        title={
          <>
            {name(c.platform)} <PlatformBadge platform={c.platform} status={c.status} />
          </>
        }
        right={
          <span className="actions center-y">
            <span className="small faint">connected {fmtDate(c.createdAt)}</span>
            {!locked && (
              <ActionButton
                act={act}
                variant="danger"
                label="Disconnect"
                input={{ action: 'disconnect_platform', platform: c.platform }}
                confirm={`Disconnect ${name(c.platform)} for ${email}? Their stored tokens are deleted and their AI loses access until they reconnect.`}
              />
            )}
          </span>
        }
      />
      <CardBody>
        <div className="meta-line">
          <span>
            As <b>{c.externalAccountName ?? '—'}</b> <span className="faint mono">{c.externalAccountId ?? ''}</span>
          </span>
          <span>
            <b>{c.accounts}</b> ad accounts
            {c.syncedAt ? ` · synced ${timeAgo(c.syncedAt)}` : ''}
          </span>
          {days !== null && (
            <span>
              Token{' '}
              {days < 0 ? (
                <b className="text-danger">expired</b>
              ) : (
                <>
                  expires in <b>{days} days</b>
                </>
              )}
            </span>
          )}
        </div>
        {c.lastError && (
          <div className="note note-danger mt-0 mb-12">
            <Icon name="alert" />
            <span>{c.lastError}</span>
          </div>
        )}
        {c.scopes && (
          <p className="small faint mt-10">
            Scopes: <span className="mono">{c.scopes}</span>
          </p>
        )}
      </CardBody>
    </Card>
  );
}

function AdminActions({ d, self, locked, act }: { d: AdminUserDetail; self: boolean; locked: boolean; act: Run }) {
  const u = d.user;
  const plan = usePlanName();
  const viewerIsSuper = d.viewerIsSuper;
  const targetIsSuper = u.isSuper;
  const compUntil = d.comp?.currentPeriodEnd ? ` until ${fmtDate(d.comp.currentPeriodEnd)}` : ', no end date';
  const submit = (e: FormEvent<HTMLFormElement>, confirmText?: string) => {
    e.preventDefault();
    const form = e.currentTarget;
    const { action, ...fields } = fieldsOf(e);
    act.run({ action: action as AdminActionInput['action'], ...fields }, confirmText, () => form.reset());
  };
  return (
    <Card>
      <CardHead title="Admin actions" />
      <CardBody className="act-body">
        <div className="act-group">
          <b>Free plan</b>
          {d.comp && (
            <>
              <p className="small muted">
                {plan(d.comp.plan)} for free{compUntil}.
              </p>
              <ActionButton
                act={act}
                label="Remove free plan"
                input={{ action: 'remove_comp' }}
                confirm={`Remove the free plan from ${u.email}? They go back to their paid plan or Free.`}
              />
            </>
          )}
          <form className="act-grid" onSubmit={(e) => submit(e)}>
            <input type="hidden" name="action" value="comp_plan" />
            <select className="input" name="plan" aria-label="Plan to grant" defaultValue="pro">
              <option value="pro">{plan('pro')}</option>
              <option value="starter">{plan('starter')}</option>
              <option value="agency">{plan('agency')}</option>
            </select>
            <select className="input" name="months" aria-label="How long" defaultValue="1">
              <option value="1">1 month</option>
              <option value="3">3 months</option>
              <option value="6">6 months</option>
              <option value="12">12 months</option>
              <option value="forever">No end date</option>
            </select>
            <input className="input" name="reason" placeholder="Reason (optional)" aria-label="Reason" style={{ gridColumn: '1/-1' }} />
            <Button type="submit" size="sm" disabled={act.busy} style={{ gridColumn: '1/-1' }}>
              {d.comp ? 'Replace free plan' : 'Grant free plan'}
            </Button>
          </form>
          <p className="small faint">Doesn't charge or touch the payment provider. Ends automatically.</p>
        </div>
        {targetIsSuper && (
          <p className="small mb-6">
            <Badge tone="ok">super admin</Badge> <span className="faint">Managed in ADMIN_EMAILS.</span>
          </p>
        )}
        <div className="act-group">
          <b>Access</b>
          <div className="actions">
            {self ? (
              <p className="small faint">Use your own dashboard for your account.</p>
            ) : locked ? (
              <p className="small faint">Super admins can only be changed through ADMIN_EMAILS.</p>
            ) : (
              <>
                <ActionButton
                  act={act}
                  label="Sign out everywhere"
                  input={{ action: 'sign_out' }}
                  confirm={`Sign ${u.email} out of every browser?`}
                />
                <ActionButton
                  act={act}
                  variant="danger"
                  label="Revoke all AI access"
                  input={{ action: 'revoke_ai_access' }}
                  confirm={`Revoke every OAuth app and private link for ${u.email}? Their AI assistants stop working until they reconnect.`}
                />
              </>
            )}
          </div>
        </div>
        <div className="act-group">
          <b>Role</b>
          <div className="actions">
            {targetIsSuper ? (
              <p className="small faint">Super admin.</p>
            ) : !viewerIsSuper ? (
              <p className="small faint">{u.isAdmin ? 'Admin. ' : ''}Only a super admin can change roles.</p>
            ) : u.isAdmin ? (
              <ActionButton
                act={act}
                label="Remove admin"
                input={{ action: 'remove_admin' }}
                confirm={`Remove admin rights from ${u.email}?`}
              />
            ) : (
              <ActionButton
                act={act}
                label="Make admin"
                input={{ action: 'make_admin' }}
                confirm={`Give ${u.email} full admin access, including these actions?`}
              />
            )}
          </div>
        </div>
        {!self && !locked && (
          <div className="act-group danger-zone">
            <b>Danger zone</b>
            {u.suspendedAt ? (
              <ActionButton
                act={act}
                variant="primary"
                label="Lift suspension"
                input={{ action: 'unsuspend' }}
                confirm={`Let ${u.email} use the service again?`}
              />
            ) : (
              <form
                className="act-inline"
                onSubmit={(e) =>
                  submit(e, `Suspend ${u.email}? They are logged out and their AI apps stop working until you lift it.`)
                }
              >
                <input type="hidden" name="action" value="suspend" />
                <input className="input" name="reason" placeholder="Reason (required)" aria-label="Suspension reason" required />
                <Button type="submit" size="sm" variant="danger" disabled={act.busy}>
                  Suspend
                </Button>
              </form>
            )}
            {viewerIsSuper ? (
              <>
                <form className="act-inline" onSubmit={(e) => submit(e)}>
                  <input type="hidden" name="action" value="delete_user" />
                  <input
                    className="input"
                    name="confirm"
                    placeholder={`Type ${u.email} to delete`}
                    aria-label="Type the email to confirm deletion"
                    autoComplete="off"
                    required
                  />
                  <Button type="submit" size="sm" variant="danger" disabled={act.busy}>
                    Delete
                  </Button>
                </form>
                <p className="small faint">Deleting removes the account, connections, links and call log for good.</p>
              </>
            ) : (
              <p className="small faint">Only a super admin can delete accounts.</p>
            )}
          </div>
        )}
      </CardBody>
    </Card>
  );
}

function UserDetail({ d }: { d: AdminUserDetail }) {
  const viewer = useUser();
  const { plans } = useMeta();
  const plan = usePlanName();
  const { name } = usePlatformNames();
  const act = useRunAction(d.user.id);
  const u = d.user;
  const self = u.id === viewer.id;
  // Super admins (ADMIN_EMAILS) are protected; only super admins manage roles and deletions.
  const locked = !self && u.isSuper;
  const planCalls = plans.find((p) => p.id === d.plan)?.calls ?? 0;
  const usedPct = planCalls ? Math.round((d.totals.month / planCalls) * 100) : 0;
  const sub = d.subs[0];
  const toolMax = Math.max(1, ...d.tools.map((t) => t.calls));
  const clientMax = Math.max(1, ...d.clients.map((c) => c.calls));
  const planHint = d.comp
    ? `free plan${d.comp.currentPeriodEnd ? ` until ${fmtDate(d.comp.currentPeriodEnd)}` : ', no end date'}`
    : sub
      ? `${sub.status}${sub.currentPeriodEnd ? ` · ${sub.cancelAtPeriodEnd ? 'ends' : 'renews'} ${fmtDate(sub.currentPeriodEnd)}` : ''}`
      : 'no subscription';

  return (
    <>
      <p className="small" style={{ margin: '-4px 0 12px' }}>
        <Link to="/admin/users">
          <Icon name="arrow" size={12} /> All users
        </Link>
      </p>
      {u.suspendedAt && (
        <Flash kind="err">
          Suspended {fmtDateTime(u.suspendedAt)}
          {u.suspendedReason ? `: ${u.suspendedReason}` : ''}. They can't log in and their AI apps are blocked.
        </Flash>
      )}
      <div className="kpis small-kpis">
        <Kpi label="Plan" value={plan(d.plan)} hint={planHint} />
        <Kpi
          label="Calls this month"
          value={`${num(d.totals.month)} / ${num(planCalls)}`}
          hint={`${usedPct}% of plan`}
          warn={usedPct >= 80}
        />
        <Kpi label="All-time calls" value={num(d.totals.total)} hint={`${num(d.totals.errors30)} errors in 30 days`} />
        <Kpi label="Platforms" value={d.connections.length ? d.connections.map((c) => name(c.platform)).join(' + ') : 'None'} />
        <Kpi label="Joined" value={fmtDate(u.createdAt)} hint={u.isAdmin ? 'admin' : undefined} />
      </div>
      <div className="dash">
        <div className="col">
          <Card>
            <CardHead
              title="Calls per day"
              right={
                <Link className="small" to={`/admin/calls?q=${encodeURIComponent(u.email)}`}>
                  All calls by this user
                </Link>
              }
            />
            <CardBody>
              <StackedBars days={d.daily} series={[...CALL_SERIES]} height={100} />
            </CardBody>
          </Card>
          {d.connections.length ? (
            d.connections.map((c) => (
              <ConnectionCard key={c.id} c={c} email={u.email} locked={locked} act={act} />
            ))
          ) : (
            <Card pad>
              <p className="muted">No platform connected yet.</p>
            </Card>
          )}
          <Card>
            <CardHead title="Recent calls" />
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>When</th>
                    <th>Tool</th>
                    <th>Status</th>
                    <th>Time</th>
                  </tr>
                </thead>
                <tbody>
                  {d.recent.length ? (
                    d.recent.map((r) => (
                      <tr key={r.id}>
                        <td className="small muted">{timeAgo(r.createdAt)}</td>
                        <td className="ell">
                          <Link to={`/admin/calls/${r.id}`}>
                            <code>{r.toolName}</code>
                          </Link>
                          {r.errorMessage && <div className="small faint ell">{r.errorMessage}</div>}
                        </td>
                        <td>
                          <StatusBadge status={r.status} />
                        </td>
                        <td className="small muted tnum">{r.durationMs ?? '—'} ms</td>
                      </tr>
                    ))
                  ) : (
                    <EmptyRow cols={4}>No calls yet</EmptyRow>
                  )}
                </tbody>
              </table>
            </div>
          </Card>
        </div>
        <aside className="col">
          <AdminActions d={d} self={self} locked={locked} act={act} />
          <Card>
            <CardHead title="Top tools" right={<span className="small faint">30 days</span>} />
            <CardBody>
              {d.tools.length ? (
                d.tools.map((t) => (
                  <HBar
                    key={t.toolName}
                    label={<code>{t.toolName}</code>}
                    value={t.calls}
                    max={toolMax}
                    extra={t.errors ? <span className="faint"> · {t.errors} err</span> : undefined}
                  />
                ))
              ) : (
                <p className="small muted">No calls.</p>
              )}
            </CardBody>
          </Card>
          <Card>
            <CardHead title="AI clients" />
            <CardBody>
              {d.clients.length ? (
                d.clients.map((c) => <HBar key={c.client} label={c.client} value={c.calls} max={clientMax} />)
              ) : (
                <p className="small muted">No calls.</p>
              )}
            </CardBody>
          </Card>
          <Card>
            <CardHead title="Ad accounts used" />
            <CardBody>
              {d.accounts.length ? (
                d.accounts.map((a) => (
                  <div className="row-item" key={`${a.platform}:${a.accountId}`}>
                    <span className="mono small">{a.accountId}</span>
                    <span className="small muted">
                      {name(a.platform)} · {num(a.calls)}
                    </span>
                  </div>
                ))
              ) : (
                <p className="small muted">No account-specific calls.</p>
              )}
            </CardBody>
          </Card>
          <Card>
            <CardHead title="Access" />
            <CardBody>
              <b className="small">OAuth apps</b>
              {d.apps.length ? (
                d.apps.map((a) => (
                  <div className="row-item" key={a.clientId}>
                    <span className="small">
                      {a.clientName ?? 'MCP client'} {!a.active && <Badge plain>revoked</Badge>}
                      <span className="faint"> · {a.lastUsedAt ? timeAgo(a.lastUsedAt) : 'never used'}</span>
                    </span>
                    {a.active && !locked && (
                      <ActionButton
                        act={act}
                        variant="danger"
                        label="Revoke"
                        input={{ action: 'revoke_app', client_id: a.clientId }}
                        confirm={`Revoke ${a.clientName ?? 'this app'} for ${u.email}?`}
                      />
                    )}
                  </div>
                ))
              ) : (
                <p className="small faint">None</p>
              )}
              <b className="small mt-10" style={{ display: 'block' }}>
                Private links
              </b>
              {d.links.length ? (
                d.links.map((l) => (
                  <div className="row-item" key={l.id}>
                    <span className="small">
                      {l.revokedAt ? 'revoked' : 'active'} · created {fmtDate(l.createdAt)}
                    </span>
                    <span className="small faint">{l.lastUsedAt ? `used ${timeAgo(l.lastUsedAt)}` : 'never used'}</span>
                  </div>
                ))
              ) : (
                <p className="small faint">None</p>
              )}
            </CardBody>
          </Card>
          <Card>
            <CardHead title="Billing" right={<Link className="small" to="/admin/billing">All billing</Link>} />
            <CardBody>
              {d.subs.length ? (
                d.subs.map((s) => (
                  <div className="row-item" key={s.id}>
                    <span className="small">
                      <PlanBadge plan={s.plan} status={s.status} /> {s.billingInterval}
                    </span>
                    <span className="small faint mono">{s.providerSubscriptionId}</span>
                  </div>
                ))
              ) : (
                <p className="small faint">Never subscribed</p>
              )}
              {d.events.length > 0 && (
                <>
                  <b className="small mt-10" style={{ display: 'block' }}>
                    Webhook events
                  </b>
                  {d.events.map((e, i) => (
                    <div className="row-item" key={e.eventId ?? i}>
                      <span className="small mono">{e.eventType}</span>
                      <span className={e.error ? 'small' : 'small faint'}>{e.error ? 'failed' : timeAgo(e.receivedAt)}</span>
                    </div>
                  ))}
                </>
              )}
            </CardBody>
          </Card>
          <Card>
            <CardHead title="Admin history" />
            <CardBody style={{ paddingTop: 6 }}>
              {d.audit.length ? (
                d.audit.map((a, i) => (
                  <div className="row-item" key={i} style={{ alignItems: 'flex-start' }}>
                    <span className="small">
                      <ActionText entry={a} />
                      <div className="faint">by {a.adminEmail}</div>
                    </span>
                    <span className="small faint" style={{ whiteSpace: 'nowrap' }}>
                      {timeAgo(a.createdAt)}
                    </span>
                  </div>
                ))
              ) : (
                <p className="small faint">No admin actions on this user yet.</p>
              )}
            </CardBody>
          </Card>
        </aside>
      </div>
    </>
  );
}

/** /admin/users/:id: one user's plan, usage, connections and access, with the audited admin actions. */
export default function AdminUserPage() {
  const { id = '' } = useParams();
  const user = useAdminUser(id);
  return (
    <AdminShell
      title={user.data?.user.email ?? 'User'}
      sub={user.data ? `User since ${fmtDate(user.data.user.createdAt)}` : ' '}
    >
      <QueryState query={user}>{(d) => <UserDetail d={d} />}</QueryState>
    </AdminShell>
  );
}
