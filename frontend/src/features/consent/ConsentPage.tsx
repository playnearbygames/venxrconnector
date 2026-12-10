import { Navigate, useLocation, useNavigate, useSearchParams } from 'react-router';
import { useConsentDecision, useConsentRequest } from '../../api/account.ts';
import { useLogout, useMe } from '../../api/auth.ts';
import { errorMessage } from '../../api/client.ts';
import { useMeta } from '../../api/public.ts';
import type { ConsentRequest } from '../../api/types.ts';
import { Button } from '../../components/Button.tsx';
import { Loading, QueryState } from '../../components/QueryState.tsx';
import { useHead } from '../../lib/head.tsx';
import { AuthShell } from '../auth/AuthShell.tsx';

function Expired() {
  useHead('Link expired');
  return (
    <div className="auth-wrap">
      <div className="card auth-card">
        <h1>This request expired</h1>
        <p className="muted">Go back to your AI app and click Connect again.</p>
      </div>
    </div>
  );
}

function Consent({ requestId, req }: { requestId: string; req: ConsentRequest }) {
  const { brand } = useMeta();
  const decide = useConsentDecision();
  const logout = useLogout();
  const navigate = useNavigate();
  const here = `/oauth/consent?req=${encodeURIComponent(requestId)}`;
  useHead(`Connect ${req.clientName}`);

  // The redirect goes back to the AI client (its registered redirect URI), so it is a full page navigation.
  const answer = (approve: boolean) =>
    decide.mutate({ requestId, approve }, { onSuccess: ({ redirect }) => window.location.assign(redirect) });

  return (
    <AuthShell
      className="consent"
      title={`Connect ${req.clientName}?`}
      sub={
        <>
          <b>{req.clientName}</b> ({req.redirectHost}) wants to use your {brand} account <b>{req.email}</b>.
        </>
      }
      error={decide.isError ? errorMessage(decide.error) : null}
    >
      <ul>
        <li>Read campaigns, ads, audiences and performance in the ad accounts you enabled</li>
        <li>Create, edit, pause and remove ads when you approve it in the app</li>
        <li>Calls count toward your plan and appear in your call log</li>
      </ul>
      <div className="actions mt-20">
        <Button size="lg" className="flex-1" disabled={decide.isPending} onClick={() => answer(true)}>
          Allow access
        </Button>
        <Button variant="ghost" size="lg" disabled={decide.isPending} onClick={() => answer(false)}>
          Cancel
        </Button>
      </div>
      <p className="small faint mt-16">
        You can revoke access any time on your dashboard. Not {req.email}?{' '}
        <button
          type="button"
          className="link-button"
          onClick={() => logout.mutate(undefined, { onSuccess: () => navigate(`/login?next=${encodeURIComponent(here)}`) })}
        >
          Log out
        </button>
      </p>
    </AuthShell>
  );
}

/** /oauth/consent?req=…: an MCP client (Claude, ChatGPT…) asks to use the account. */
export default function ConsentPage() {
  const [params] = useSearchParams();
  const requestId = params.get('req') ?? '';
  const { pathname, search } = useLocation();
  const me = useMe();
  const request = useConsentRequest(me.data ? requestId : '');

  if (!requestId) return <Expired />;
  if (me.data === undefined) return <Loading />;
  if (me.data === null) return <Navigate replace to={`/login?next=${encodeURIComponent(pathname + search)}`} />;
  return <QueryState query={request}>{(req) => (req ? <Consent requestId={requestId} req={req} /> : <Expired />)}</QueryState>;
}
