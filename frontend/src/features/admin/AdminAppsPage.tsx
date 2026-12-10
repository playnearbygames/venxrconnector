import { useAdminApps } from '../../api/admin.ts';
import type { AdminApps } from '../../api/types.ts';
import { Card } from '../../components/Card.tsx';
import { EmptyRow } from '../../components/EmptyState.tsx';
import { QueryState } from '../../components/QueryState.tsx';
import { fmtDate, num, timeAgo } from '../../lib/format.ts';
import { AdminShell } from './AdminShell.tsx';

/** The redirect URI's host, or the URI itself for custom schemes (claude://…). */
function redirectHost(redirect: string | null) {
  if (!redirect) return '—';
  try {
    return new URL(redirect).host || redirect;
  } catch {
    return redirect;
  }
}

function AppsTable({ rows }: { rows: AdminApps }) {
  return (
    <Card>
      <div className="table-wrap">
        <table className="admin-table">
          <thead>
            <tr>
              <th>Client</th>
              <th>Redirect</th>
              <th>Users</th>
              <th>Live tokens</th>
              <th>Calls 30d</th>
              <th>Last used</th>
              <th>Registered</th>
            </tr>
          </thead>
          <tbody>
            {rows.length ? (
              rows.map((r) => (
                <tr key={r.clientId}>
                  <td>
                    <b>{r.clientName ?? 'Unnamed client'}</b>
                    <div className="small faint mono">{r.clientId.slice(0, 8)}…</div>
                  </td>
                  <td className="small mono">{redirectHost(r.redirect)}</td>
                  <td className="tnum">{num(r.users)}</td>
                  <td className="tnum">{num(r.activeTokens)}</td>
                  <td className="tnum">{num(r.calls30)}</td>
                  <td className="small muted">{r.lastUsed ? timeAgo(r.lastUsed) : 'never'}</td>
                  <td className="small muted">{fmtDate(r.createdAt)}</td>
                </tr>
              ))
            ) : (
              <EmptyRow cols={7}>No AI apps have connected with OAuth yet</EmptyRow>
            )}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

/** /admin/apps: every MCP client that registered through OAuth. */
export default function AdminAppsPage() {
  const apps = useAdminApps();
  return (
    <AdminShell title="AI apps" sub="MCP clients that connected through OAuth.">
      <p className="small muted mb-12">
        Every MCP client that registered through OAuth (dynamic client registration). One AI product can register
        several times, for example once per device.
      </p>
      <QueryState query={apps}>{(rows) => <AppsTable rows={rows} />}</QueryState>
    </AdminShell>
  );
}
