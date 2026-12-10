import { useParams } from 'react-router';
import { useCall } from '../../api/dashboard.ts';
import { useMeta } from '../../api/public.ts';
import { useHead } from '../../lib/head.tsx';
import { CallTracePage } from '../calls/CallTrace.tsx';

/** /dashboard/activity/:id: one of the user's calls with its arguments, response and upstream API requests. */
export default function CallPage() {
  const { id = '' } = useParams();
  const { brand } = useMeta();
  const call = useCall(id);
  useHead(`${call.data?.toolName ?? 'Call'} · Activity · ${brand}`);
  return <CallTracePage call={call} back="/dashboard/activity" backLabel="Back to activity" />;
}
