import { useCallback } from 'react';
import { Link } from 'react-router';
import { useMeta } from '../../api/public.ts';
import type { AdminAction, AdminAuditEntry } from '../../api/types.ts';
import { Badge } from '../../components/Badge.tsx';
import { planName } from '../../lib/plans.ts';
import { usePlatformNames } from '../calls/filters.tsx';

/** Admin panel building blocks: badges, plan names and the audit-log wording. */

export { Kpi } from '../../components/PageHead.tsx';
export { HBar, StackedBars } from '../../components/Charts.tsx';

/** Thin usage bar under a number (calls this month, near-limit users). */
export function MiniMeter({ pct }: { pct: number }) {
  const level = pct >= 100 ? 'full' : pct >= 80 ? 'warn' : '';
  return (
    <div className={['meter', level].filter(Boolean).join(' ')} style={{ marginTop: 4, height: 6 }}>
      <div style={{ width: `${Math.max(0, Math.min(100, pct))}%` }} />
    </div>
  );
}

/** Plan display name from the live plan list. */
export function usePlanName() {
  const { plans } = useMeta();
  return useCallback((id: string | null | undefined) => planName(id, plans), [plans]);
}

export function PlanBadge({ plan, status }: { plan: string; status?: string | null }) {
  const name = usePlanName();
  const tone = plan === 'free' ? undefined : status === 'past_due' ? 'warn' : 'ok';
  return (
    <Badge tone={tone} plain={plan === 'free'}>
      {name(plan)}
      {status && status !== 'active' && plan !== 'free' ? ` · ${status.replace('_', ' ')}` : ''}
    </Badge>
  );
}

export function PlatformBadge({ platform, status = 'active' }: { platform: string; status?: string }) {
  const { name } = usePlatformNames();
  const ok = status === 'active';
  return (
    <Badge tone={ok ? 'ok' : 'danger'} plain>
      {name(platform)}
      {ok ? '' : ' · reconnect'}
    </Badge>
  );
}

export const UserLink = ({ id, email }: { id: string; email: string }) => <Link to={`/admin/users/${id}`}>{email}</Link>;

export const ACTION_LABEL: Record<AdminAction, string> = {
  comp_plan: 'Granted a free plan',
  remove_comp: 'Removed the free plan',
  suspend: 'Suspended the account',
  unsuspend: 'Lifted the suspension',
  sign_out: 'Signed out of all devices',
  revoke_ai_access: 'Revoked all AI access',
  revoke_app: 'Revoked an AI app',
  disconnect_platform: 'Disconnected a platform',
  make_admin: 'Made admin',
  remove_admin: 'Removed admin',
  delete_user: 'Deleted the account',
};

/** "Granted a free plan · Pro · 3 mo · “beta tester”" for the audit logs. */
export function ActionText({ entry }: { entry: Pick<AdminAuditEntry, 'action' | 'details'> }) {
  const plan = usePlanName();
  const { name } = usePlatformNames();
  const d = (entry.details ?? {}) as Record<string, unknown>;
  const s = (v: unknown) => (v === undefined || v === null || v === '' ? '' : String(v));
  const bits = [
    d.plan ? `${plan(s(d.plan))}${d.months ? ` · ${d.months === 'forever' ? 'no end date' : `${s(d.months)} mo`}` : ''}` : '',
    d.platform ? name(s(d.platform)) : '',
    s(d.client_name),
    d.reason ? `“${s(d.reason)}”` : '',
    d.oauth_tokens !== undefined ? `${s(d.oauth_tokens)} OAuth tokens, ${s(d.private_links)} links` : '',
    d.sessions !== undefined ? `${s(d.sessions)} sessions` : '',
  ].filter(Boolean);
  return (
    <>
      {ACTION_LABEL[entry.action] ?? entry.action}
      {bits.length > 0 && <span className="faint"> · {bits.join(' · ')}</span>}
    </>
  );
}
