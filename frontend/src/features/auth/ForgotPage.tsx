import { useState, type FormEvent } from 'react';
import { Link, useSearchParams } from 'react-router';
import { useForgotPassword } from '../../api/auth.ts';
import { errorMessage } from '../../api/client.ts';
import { useMeta } from '../../api/public.ts';
import { Button, ButtonLink } from '../../components/Button.tsx';
import { Field } from '../../components/Field.tsx';
import { useHead } from '../../lib/head.tsx';
import { AuthShell } from './AuthShell.tsx';

export default function ForgotPage() {
  const { brand } = useMeta();
  const [params] = useSearchParams();
  const forgot = useForgotPassword();
  const [sentTo, setSentTo] = useState<string | null>(null);
  useHead(sentTo ? `Check your email · ${brand}` : `Reset password · ${brand}`);

  const send = (email: string) => forgot.mutate(email, { onSuccess: () => setSentTo(email) });
  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    send(String(new FormData(e.currentTarget).get('email') ?? '').trim());
  };

  if (sentTo !== null)
    return (
      <AuthShell
        title="Check your email"
        sub={
          <>
            If an account exists for <b>{sentTo}</b>, we&apos;ve sent a link to reset your password. It expires in 1 hour.
          </>
        }
      >
        <p className="small muted mt-16">
          No email after a few minutes? Check spam, or{' '}
          <button type="button" className="link-button" onClick={() => setSentTo(null)}>
            send it again
          </button>
          .
        </p>
        <ButtonLink variant="ghost" block className="mt-14" to="/login">
          Back to log in
        </ButtonLink>
      </AuthShell>
    );

  return (
    <AuthShell
      title="Reset your password"
      sub="Enter your account's email and we'll send you a link to choose a new password."
      error={forgot.isError ? errorMessage(forgot.error) : null}
    >
      <form onSubmit={submit}>
        <Field
          id="email"
          label="Email"
          type="email"
          required
          autoComplete="email"
          defaultValue={params.get('email') ?? ''}
          placeholder="you@company.com"
          autoFocus
        />
        <Button type="submit" size="lg" block className="mt-18" disabled={forgot.isPending}>
          Send reset link
        </Button>
      </form>
      <p className="small muted center mt-16">
        <Link to="/login">Back to log in</Link>
      </p>
    </AuthShell>
  );
}
