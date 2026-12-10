import { useEffect, useRef } from 'react';
import { useNavigate, useSearchParams } from 'react-router';
import { useMe, useVerifyEmail } from '../../api/auth.ts';
import { isApiError } from '../../api/client.ts';
import { Loading } from '../../components/QueryState.tsx';
import { useHead } from '../../lib/head.tsx';
import { withMsg } from '../../lib/notify.ts';
import { LinkProblem } from './AuthShell.tsx';

/** /verify?token=… from the confirmation email: confirms once, then goes to the dashboard (or log in). */
export default function VerifyPage() {
  const [params] = useSearchParams();
  const token = params.get('token') ?? '';
  const me = useMe();
  const verify = useVerifyEmail();
  const navigate = useNavigate();
  const sent = useRef(false);
  const signedIn = Boolean(me.data);
  useHead('Confirm your email');

  useEffect(() => {
    if (sent.current || !token || me.isPending) return;
    sent.current = true;
    verify.mutate(token, {
      onSuccess: () => navigate(withMsg(signedIn ? '/dashboard' : '/login', 'Email confirmed. Thanks!'), { replace: true }),
    });
  }, [token, me.isPending, signedIn, verify, navigate]);

  if (!token || verify.isError)
    return (
      <LinkProblem
        title="This link has expired"
        message={
          !token || isApiError(verify.error, 410)
            ? 'Confirmation links expire after 3 days. Log in to get a new one.'
            : 'We couldn’t confirm your email right now. Please try the link again.'
        }
        href={signedIn ? '/dashboard/account' : '/login'}
        label={signedIn ? 'Go to Account' : 'Log in'}
      />
    );
  return <Loading />;
}
