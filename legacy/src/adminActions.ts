import { randomUUID } from 'node:crypto';
import { one, pool, query } from './db.js';
import { type PlanId, PAID_PLANS, PLANS } from './plans.js';
import { type User, isSuperAdmin } from './repo.js';

/**
 * Everything an admin can change about a user. Every action is written to admin_actions (who, whom,
 * what, details) in the same transaction as the change, so the audit log can't miss one.
 */

export type AdminAction =
  | 'comp_plan'
  | 'remove_comp'
  | 'suspend'
  | 'unsuspend'
  | 'sign_out'
  | 'revoke_ai_access'
  | 'revoke_app'
  | 'disconnect_platform'
  | 'make_admin'
  | 'remove_admin'
  | 'delete_user';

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

export class ActionError extends Error {}

interface Target {
  id: string;
  email: string;
  is_admin: boolean;
  suspended_at: Date | null;
}

/** Runs one admin action and its audit-log row in a single transaction. Returns a message for the admin. */
export async function runAdminAction(admin: User, targetId: string, action: AdminAction, input: Record<string, string>): Promise<string> {
  const target = await one<Target>('select id, email, is_admin, suspended_at from users where id = $1', [targetId]);
  if (!target) throw new ActionError('User not found.');
  const self = target.id === admin.id;
  if (self && ['suspend', 'remove_admin', 'delete_user', 'revoke_ai_access', 'sign_out'].includes(action))
    throw new ActionError("You can't do that to your own account from the admin panel.");
  // Granting or removing admin rights and deleting accounts are super-admin only.
  if (['make_admin', 'remove_admin', 'delete_user'].includes(action) && !isSuperAdmin(admin))
    throw new ActionError('Only a super admin (listed in ADMIN_EMAILS) can do that.');
  // Super admins are protected: they are managed through ADMIN_EMAILS, not the panel.
  if (!self && isSuperAdmin(target) && ['suspend', 'remove_admin', 'delete_user', 'revoke_ai_access', 'sign_out', 'disconnect_platform', 'revoke_app'].includes(action))
    throw new ActionError('That user is a super admin. Remove them from ADMIN_EMAILS first.');

  const client = await pool.connect();
  const q = (sql: string, params: unknown[] = []) => client.query(sql, params);
  let details: Record<string, unknown> = {};
  let message = '';
  try {
    await q('begin');
    switch (action) {
      case 'comp_plan': {
        const plan = input.plan as PlanId;
        if (!PAID_PLANS.includes(plan)) throw new ActionError('Pick Starter, Pro or Agency.');
        const months = input.months === 'forever' ? null : Number(input.months);
        if (months !== null && ![1, 3, 6, 12].includes(months)) throw new ActionError('Pick how long the free plan lasts.');
        const reason = (input.reason ?? '').trim().slice(0, 200);
        // One comp plan at a time: end any previous one first.
        await q(`update subscriptions set status = 'canceled', updated_at = now() where user_id = $1 and provider = 'manual' and status <> 'canceled'`, [target.id]);
        await q(
          `insert into subscriptions(user_id, provider, provider_subscription_id, plan, billing_interval, status, current_period_start, current_period_end, raw)
           values ($1, 'manual', $2, $3, 'month', 'active', now(), $4, $5)`,
          [target.id, `manual_${randomUUID()}`, plan, months ? new Date(Date.now() + months * 30 * 864e5) : null, JSON.stringify({ granted_by: admin.email, reason })],
        );
        details = { plan, months: months ?? 'forever', reason };
        message = `${target.email} now has ${PLANS[plan].name} for free${months ? ` for ${months} month${months === 1 ? '' : 's'}` : ''}.`;
        break;
      }
      case 'remove_comp': {
        const r = await q(`update subscriptions set status = 'canceled', updated_at = now() where user_id = $1 and provider = 'manual' and status <> 'canceled'`, [target.id]);
        if (!r.rowCount) throw new ActionError('This user has no free plan to remove.');
        message = `Free plan removed from ${target.email}.`;
        break;
      }
      case 'suspend': {
        const reason = (input.reason ?? '').trim().slice(0, 300);
        if (!reason) throw new ActionError('Add a reason for the suspension. It is kept in the audit log.');
        await q('update users set suspended_at = now(), suspended_reason = $2 where id = $1', [target.id, reason]);
        await q('delete from sessions where user_id = $1', [target.id]);
        details = { reason };
        message = `${target.email} is suspended. Their sessions, private link and AI apps stop working immediately.`;
        break;
      }
      case 'unsuspend': {
        if (!target.suspended_at) throw new ActionError('This account is not suspended.');
        await q('update users set suspended_at = null, suspended_reason = null where id = $1', [target.id]);
        message = `${target.email} can use venxr again.`;
        break;
      }
      case 'sign_out': {
        const r = await q('delete from sessions where user_id = $1', [target.id]);
        details = { sessions: r.rowCount };
        message = `Signed ${target.email} out of ${r.rowCount} session${r.rowCount === 1 ? '' : 's'}.`;
        break;
      }
      case 'revoke_ai_access': {
        const a = await q('update oauth_tokens set revoked_at = now() where user_id = $1 and revoked_at is null', [target.id]);
        const l = await q('update mcp_tokens set revoked_at = now() where user_id = $1 and revoked_at is null', [target.id]);
        details = { oauth_tokens: a.rowCount, private_links: l.rowCount };
        message = `Revoked ${a.rowCount} OAuth token${a.rowCount === 1 ? '' : 's'} and ${l.rowCount} private link${l.rowCount === 1 ? '' : 's'}. ${target.email} must reconnect their AI apps.`;
        break;
      }
      case 'revoke_app': {
        const clientId = String(input.client_id ?? '');
        const r = await q('update oauth_tokens set revoked_at = now() where user_id = $1 and client_id = $2 and revoked_at is null', [target.id, clientId]);
        const name = await q(`select info->>'client_name' as n from oauth_clients where client_id = $1`, [clientId]);
        details = { client_id: clientId, client_name: name.rows[0]?.n ?? null, tokens: r.rowCount };
        message = `Revoked ${name.rows[0]?.n ?? 'that app'} for ${target.email}.`;
        break;
      }
      case 'disconnect_platform': {
        const platform = input.platform;
        if (platform !== 'meta' && platform !== 'google' && platform !== 'dv360') throw new ActionError('Unknown platform.');
        const r = await q('delete from connections where user_id = $1 and platform = $2', [target.id, platform]);
        if (!r.rowCount) throw new ActionError('That platform is not connected.');
        details = { platform };
        message = `Disconnected ${platform === 'meta' ? 'Meta Ads' : 'Google Ads'} for ${target.email}. Stored tokens were deleted.`;
        break;
      }
      case 'make_admin':
      case 'remove_admin': {
        await q('update users set is_admin = $2 where id = $1', [target.id, action === 'make_admin']);
        message = action === 'make_admin' ? `${target.email} is now an admin.` : `${target.email} is no longer an admin (unless listed in ADMIN_EMAILS).`;
        break;
      }
      case 'delete_user': {
        if ((input.confirm ?? '').trim().toLowerCase() !== target.email.toLowerCase())
          throw new ActionError('Type the user’s email exactly to confirm the deletion.');
        const paid = await q(`select 1 from subscriptions where user_id = $1 and provider in ('paddle', 'revenuecat', 'dodo') and status in ('active','trialing','past_due') and not cancel_at_period_end`, [target.id]);
        if (paid.rowCount) throw new ActionError('This user has an active paid subscription. Cancel it in Dodo, Paddle or RevenueCat first, then delete the account.');
        details = { email: target.email };
        message = `Deleted ${target.email} and all their data.`;
        break; // the delete itself runs after the audit row is written
      }
      default:
        throw new ActionError('Unknown action.');
    }
    await q(
      `insert into admin_actions(admin_user_id, admin_email, target_user_id, target_email, action, details) values ($1, $2, $3, $4, $5, $6)`,
      [admin.id, admin.email, target.id, target.email, action, JSON.stringify(details)],
    );
    if (action === 'delete_user') await q('delete from users where id = $1', [target.id]);
    await q('commit');
    return message;
  } catch (err) {
    await q('rollback').catch(() => {});
    throw err;
  } finally {
    client.release();
  }
}

export const actionsForUser = (userId: string) =>
  query<{ admin_email: string; action: AdminAction; details: any; created_at: Date }>(
    'select admin_email, action, details, created_at from admin_actions where target_user_id = $1 order by created_at desc limit 50',
    [userId],
  );

export const recentAdminActions = () =>
  query<{ admin_email: string; target_email: string | null; target_user_id: string | null; action: AdminAction; details: any; created_at: Date }>(
    'select admin_email, target_email, target_user_id, action, details, created_at from admin_actions order by created_at desc limit 100',
  );
