import { useParams } from 'react-router';
import { useAdminCall } from '../../api/admin.ts';
import { useMeta } from '../../api/public.ts';
import { useHead } from '../../lib/head.tsx';
import { CallTracePage } from '../calls/CallTrace.tsx';

/** /admin/calls/:id: any user's call with its arguments, response and upstream API requests (no tab bar, as before). */
export default function AdminCallPage() {
  const { id = '' } = useParams();
  const { brand } = useMeta();
  const call = useAdminCall(id);
  useHead(`${call.data?.toolName ?? 'Call'} · Admin · ${brand}`);
  return <CallTracePage call={call} back="/admin/calls" backLabel="Back to all calls" admin />;
}
