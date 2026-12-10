import { Link, useSearchParams } from 'react-router';
import { useDeletionStatus, useMeta } from '../../../api/public.ts';
import { Icon } from '../../../components/Icon.tsx';
import { useHead } from '../../../lib/head.tsx';
import { useIsClient } from '../../../lib/useIsClient.ts';
import { LegalShell, SupportLink } from './LegalShell.tsx';

/** Status of a Meta deletion request (?code= from Meta's confirmation link), checked in the browser. */
function DeletionStatus({ code }: { code: string }) {
  const status = useDeletionStatus(code);
  if (status.isPending) return null;
  return (
    <div className="note note-ok">
      <Icon name="check" />
      <span>
        Deletion request <b>{code}</b>: {status.data?.status ?? 'not found'}.
      </span>
    </div>
  );
}

export default function DataDeletionPage() {
  const { brand, supportEmail } = useMeta();
  const [params] = useSearchParams();
  const isClient = useIsClient();
  const code = isClient ? params.get('code')?.trim().slice(0, 100) : undefined;
  useHead(`Data deletion · ${brand}`);
  return (
    <LegalShell title="Data deletion">
      {code && <DeletionStatus code={code} />}
      <p>You can delete the data {brand} holds about you at any time.</p>
      <h2>Remove a platform connection</h2>
      <p>
        On the dashboard, click <b>Disconnect</b> next to Meta Ads or Google Ads. We delete the stored tokens and the
        cached list of ad accounts immediately.
      </p>
      <h2>Remove {brand} from Facebook</h2>
      <p>
        In Facebook, go to <b>Settings &amp; privacy → Settings → Apps and websites</b>, find {brand} and click{' '}
        <b>Remove</b>. Meta notifies us and we delete your Meta connection automatically.
      </p>
      <h2>Delete your whole account</h2>
      <p>
        On the <Link to="/dashboard/billing">billing page</Link>, click <b>Delete account</b>. This cancels any
        subscription and permanently deletes your account, connections, MCP links and call log. Or email{' '}
        <SupportLink email={supportEmail} /> from your account email and we will do it within 30 days.
      </p>
    </LegalShell>
  );
}
