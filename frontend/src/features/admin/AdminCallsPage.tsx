import { useAdminCalls } from '../../api/admin.ts';
import { CallLog, useCallFilters } from '../calls/CallLog.tsx';
import { AdminShell } from './AdminShell.tsx';

/** The admin stats cover the last 30 days (ADMIN_STATS_DAYS in backend/app/api/routes/admin.py). */
const STATS_DAYS = 30;

/** /admin/calls: every user's tool calls, filtered through the URL; a row opens its trace. */
export default function AdminCallsPage() {
  const filters = useCallFilters();
  const calls = useAdminCalls(filters.query);
  return (
    <AdminShell title="All tool calls" sub="Every MCP tool call across all users. Click a row for the full trace.">
      <CallLog base="/admin/calls" admin calls={calls} filters={filters} statsDays={STATS_DAYS} />
    </AdminShell>
  );
}
