import type { FormEvent } from 'react';
import { Link, useSearchParams } from 'react-router';
import { useLogin } from '../../api/auth.ts';
import { errorMessage } from '../../api/client.ts';
import { useMeta } from '../../api/public.ts';
import { Button } from '../../components/Button.tsx';
import { Field, PasswordField } from '../../components/Field.tsx';
import { useHead } from '../../lib/head.tsx';
import { safeNext } from '../../lib/safeNext.ts';
import { AuthShell } from './AuthShell.tsx';
import { SocialButtons } from './SocialButtons.tsx';
import { useRedirectIfSignedIn } from './useGoTo.ts';

export default function LoginPage() {
  const { brand, authProviders } = useMeta();
  const [params] = useSearchParams();
  const next = safeNext(params.get('next'));
  const email = params.get('email') ?? '';
  const login = useLogin();
  useHead(`Log in · ${brand}`);
  useRedirectIfSignedIn(next);

  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    login.mutate(
      { email: String(form.get('email') ?? '').trim(), password: String(form.get('password') ?? '') }
    );
  };

  return (
    <AuthShell
      title="Welcome back"
      sub="Log in to manage your ad connections, plan and call log."
      error={login.isError ? errorMessage(login.error) : null}
    >
      <SocialButtons providers={authProviders} next={next} verb="Continue" />
      <form onSubmit={submit}>
        <Field
          id="email"
          label="Email"
          type="email"
          required
          defaultValue={email}
          autoComplete="email"
          placeholder="you@company.com"
          autoFocus={!authProviders.length}
        />
        <PasswordField
          id="password"
          label="Password"
          required
          minLength={8}
          autoComplete="current-password"
          labelExtra={
            <Link className="label-link" to={email ? `/forgot?email=${encodeURIComponent(email)}` : '/forgot'}>
              Forgot password?
            </Link>
          }
        />
        <Button type="submit" size="lg" block className="mt-18" disabled={login.isPending}>
          Log in
        </Button>
      </form>
      <p className="small muted center mt-16">
        New here? <Link to={`/signup?next=${encodeURIComponent(next)}`}>Create an account</Link>
      </p>
    </AuthShell>
  );
}
