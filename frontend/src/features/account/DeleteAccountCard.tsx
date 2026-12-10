import { useNavigate } from 'react-router';
import { useDeleteAccount } from '../../api/account.ts';
import { errorMessage } from '../../api/client.ts';
import { Button } from '../../components/Button.tsx';
import { Card, CardTitle } from '../../components/Card.tsx';
import { useNotify, withMsg } from '../../lib/notify.ts';

/**
 * "Delete account" with the typed confirmation the old site used. The API refuses while a paid subscription still
 * renews ("Cancel your subscription in Manage billing first"), and that message is shown here.
 */
export function DeleteAccountCard({ email }: { email: string }) {
  const del = useDeleteAccount();
  const notify = useNotify();
  const navigate = useNavigate();
  const onDelete = () => {
    if (window.prompt(`Type DELETE to permanently delete ${email}`) !== 'DELETE') return;
    del.mutate(undefined, {
      onSuccess: () => navigate(withMsg('/', 'Your account and all its data were deleted.'), { replace: true }),
      onError: (e) => notify.err(errorMessage(e)),
    });
  };
  return (
    <Card pad style={{ borderColor: 'color-mix(in srgb,var(--danger) 35%,var(--border))' }}>
      <CardTitle className="mb-6">Delete account</CardTitle>
      <p className="small muted mb-14">
        Cancels your subscription and permanently deletes your account, connections, MCP links and call log. This
        can&apos;t be undone.
      </p>
      <Button variant="danger" size="sm" disabled={del.isPending} onClick={onDelete}>
        {del.isPending ? 'Deleting…' : 'Delete my account'}
      </Button>
    </Card>
  );
}
