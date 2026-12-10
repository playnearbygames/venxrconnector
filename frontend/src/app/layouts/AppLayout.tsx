import { Outlet, useLocation } from 'react-router';
import { useResendVerification } from '../../api/auth.ts';
import { errorMessage } from '../../api/client.ts';
import type { User } from '../../api/types.ts';
import { Button } from '../../components/Button.tsx';
import { Icon } from '../../components/Icon.tsx';
import { useNotify } from '../../lib/notify.ts';
import { RequireUser } from '../guards.tsx';
import { Shell } from './Shell.tsx';

/** Banner shown inside the app until the email is confirmed. */
function VerifyBanner({ email }: { email: string }) {
  const resend = useResendVerification();
  const notify = useNotify();
  return (
    <div className="container">
      <div className="flash verify-banner">
        <Icon name="alert" />
        <span>
          Confirm <b>{email}</b> so we can send you billing and security notices. Check your inbox for the link.
        </span>
        <Button
          variant="ghost"
          size="sm"
          className="ml-auto"
          disabled={resend.isPending}
          onClick={() =>
            resend.mutate(undefined, {
              onSuccess: () => notify.ok(`We sent a confirmation link to ${email}.`),
              onError: (e) => notify.err(errorMessage(e)),
            })
          }
        >
          Resend email
        </Button>
      </div>
    </div>
  );
}

function SignedInShell({ user }: { user: User }) {
  const { pathname } = useLocation();
  const banner =
    !user.emailVerified && pathname !== '/dashboard/account' ? <VerifyBanner email={user.email} /> : undefined;
  return (
    <Shell site={false} banner={banner}>
      <Outlet context={user} />
    </Shell>
  );
}

/** /dashboard/*: signed-in users only. Pages read the user with useUser(). */
export default function AppLayout() {
  return <RequireUser>{(user) => <SignedInShell user={user} />}</RequireUser>;
}

