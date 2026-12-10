import { useState, type FormEvent } from 'react';
import { useNavigate, useSearchParams } from 'react-router';
import { useResetPassword, useResetToken } from '../../api/auth.ts';
import { errorMessage } from '../../api/client.ts';
import { useMeta } from '../../api/public.ts';
import { Button } from '../../components/Button.tsx';
import { PasswordField } from '../../components/Field.tsx';
import { QueryState } from '../../components/QueryState.tsx';
import { useHead } from '../../lib/head.tsx';
import { withMsg } from '../../lib/notify.ts';
import { AuthShell, LinkProblem } from './AuthShell.tsx';

function ResetForm({ token, email }: { token: string; email: string }) {
  const reset = useResetPassword();
  const navigate = useNavigate();
  const [mismatch, setMismatch] = useState(false);

  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const password = String(form.get('password') ?? '');
    const same = password === String(form.get('confirm') ?? '');
    setMismatch(!same);
    if (same)
      reset.mutate({ token, password }, { onSuccess: () => navigate(withMsg('/dashboard', 'Password saved. You’re logged in.')) });
  };

  const error = mismatch ? 'The two passwords don’t match.' : reset.isError ? errorMessage(reset.error) : null;
  return (
    <AuthShell
      title="Choose a new password"
      sub={
        <>
          For <b>{email}</b>. You&apos;ll be signed out on every other device.
        </>
      }
      error={error}
    >
      <form onSubmit={submit}>
        <PasswordField
          id="password"
          label="New password"
          required
          minLength={8}
          autoComplete="new-password"
          placeholder="At least 8 characters"
        />
        <PasswordField id="confirm" label="Confirm new password" required minLength={8} autoComplete="new-password" />
        <Button type="submit" size="lg" block className="mt-18" disabled={reset.isPending}>
          Save password and log in
        </Button>
      </form>
    </AuthShell>
  );
}

export default function ResetPage() {
  const { brand } = useMeta();
  const [params] = useSearchParams();
  const token = params.get('token') ?? '';
  const lookup = useResetToken(token);
  useHead(`Choose a new password · ${brand}`);

  const expired = (
    <LinkProblem
      title="This link has expired"
      message="Reset links work once and expire after 1 hour. Request a new one."
      href="/forgot"
      label="Send a new link"
    />
  );
  if (!token) return expired;
  return (
    <QueryState query={lookup}>{(data) => (data ? <ResetForm token={token} email={data.email} /> : expired)}</QueryState>
  );
}
