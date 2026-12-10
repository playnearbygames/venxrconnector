import { useActivity } from '../../api/dashboard.ts';
import { useMeta } from '../../api/public.ts';
import { PageHead } from '../../components/PageHead.tsx';
import { useHead } from '../../lib/head.tsx';
import { CallLog, NOT_BILLED_NOTE, useCallFilters } from '../calls/CallLog.tsx';

/** /dashboard/activity: the signed-in user's tool calls, filtered and paged through the URL; a row opens its trace. */
export default function ActivityPage() {
  const { brand } = useMeta();
  useHead(`Activity · ${brand}`);
  const filters = useCallFilters();
  const calls = useActivity(filters.query);
  const days = calls.data?.retentionDays;
  return (
    <div className="container pb-40">
      <PageHead
        title="Activity"
        sub={
          <>
            Every MCP tool call your AI made{days ? `, kept for ${days} days` : ''}. Click a row to see its full trace.{' '}
            {NOT_BILLED_NOTE}
          </>
        }
      />
      <CallLog
        base="/dashboard/activity"
        calls={calls}
        filters={filters}
        empty={
          <>
            No calls match. Ask your AI something like <i>&quot;List my active campaigns&quot;</i>.
          </>
        }
      />
    </div>
  );
}
