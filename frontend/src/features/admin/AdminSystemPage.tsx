import { useAdminSystem } from '../../api/admin.ts';
import type { AdminSystem } from '../../api/types.ts';
import { Card, CardBody, CardHead } from '../../components/Card.tsx';
import { EmptyRow } from '../../components/EmptyState.tsx';
import { Icon } from '../../components/Icon.tsx';
import { QueryState } from '../../components/QueryState.tsx';
import { fmtDateTime, num, timeAgo } from '../../lib/format.ts';
import { AdminShell } from './AdminShell.tsx';
import { ActionText, UserLink } from './shared.tsx';

function System({ d }: { d: AdminSystem }) {
  return (
    <>
      <div className="admin-grid">
        <Card>
          <CardHead title="Health checks" right={<span className="small faint">checked {fmtDateTime(d.db.now)}</span>} />
          <CardBody style={{ paddingTop: 6 }}>
            {d.checks.map((c) => (
              <div className="row-item" key={c.name}>
                <span>
                  <span style={{ color: c.ok ? 'var(--ok)' : 'var(--danger)' }}>
                    <Icon name={c.ok ? 'check' : 'alert'} size={14} />
                  </span>{' '}
                  {c.name}
                </span>
                <span className={c.ok ? 'small muted ta-right' : 'small ta-right'}>{c.detail}</span>
              </div>
            ))}
          </CardBody>
        </Card>
        <Card>
          <CardHead title="Database" right={<span className="small faint">{d.db.size}</span>} />
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Table</th>
                  <th>Rows (approx.)</th>
                </tr>
              </thead>
              <tbody>
                {d.tables.map((t) => (
                  <tr key={t.table}>
                    <td className="mono small">{t.table}</td>
                    <td className="tnum">{num(t.rows)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <CardBody className="small faint" style={{ borderTop: '1px solid var(--border)' }}>
            Migrations applied:{' '}
            {d.migrations.map((m, i) => (
              <span key={m.name}>
                {i > 0 && ', '}
                <span className="mono" title={fmtDateTime(m.appliedAt)}>
                  {m.name}
                </span>
              </span>
            ))}
          </CardBody>
        </Card>
      </div>
      <Card>
        <CardHead title="Admin audit log" right={<span className="small faint">every admin action, latest 100</span>} />
        <div className="table-wrap">
          <table className="admin-table">
            <thead>
              <tr>
                <th>When</th>
                <th>Admin</th>
                <th>User</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {d.audit.length ? (
                d.audit.map((a, i) => (
                  <tr key={i}>
                    <td className="small muted" title={fmtDateTime(a.createdAt)}>
                      {timeAgo(a.createdAt)}
                    </td>
                    <td className="small">{a.adminEmail}</td>
                    <td className="small ell">
                      {a.targetUserId ? (
                        <UserLink id={a.targetUserId} email={a.targetEmail ?? '—'} />
                      ) : (
                        <>
                          {a.targetEmail ?? '—'} <span className="faint">(deleted)</span>
                        </>
                      )}
                    </td>
                    <td className="small">
                      <ActionText entry={a} />
                    </td>
                  </tr>
                ))
              ) : (
                <EmptyRow cols={4}>No admin actions yet</EmptyRow>
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  );
}

/** /admin/system: configuration and service checks, database, migrations and the admin audit log. */
export default function AdminSystemPage() {
  const system = useAdminSystem();
  return (
    <AdminShell title="System" sub="Configuration, tool services, webhooks, database and the admin audit log.">
      <QueryState query={system}>{(d) => <System d={d} />}</QueryState>
    </AdminShell>
  );
}
