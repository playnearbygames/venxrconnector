import type { FormEvent } from 'react';
import { Link, useSearchParams } from 'react-router';
import { useSignup } from '../../api/auth.ts';
import { errorMessage } from '../../api/client.ts';
import { useMeta } from '../../api/public.ts';
import { Button } from '../../components/Button.tsx';
import { Field, PasswordField } from '../../components/Field.tsx';
import { Icon } from '../../components/Icon.tsx';
import { useHead } from '../../lib/head.tsx';
import { safeNext } from '../../lib/safeNext.ts';
import { AuthShell } from './AuthShell.tsx';
import { useRedirectIfSignedIn } from './useGoTo.ts';
import { SocialButtons } from './SocialButtons.tsx';

const POINTS = [
  'Meta and Google Ads: insights, reporting and campaign management',
  'Works with Claude, ChatGPT, Cursor & any MCP client',
  'Disconnect anytime',
];

export default function SignupPage() {
  const { brand, authProviders } = useMeta();
  const [params] = useSearchParams();
  const next = safeNext(params.get('next'));
  const signup = useSignup();
  useHead(`Sign up · ${brand}`);
  useRedirectIfSignedIn(next);

  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    signup.mutate(
      { email: String(form.get('email') ?? '').trim(), password: String(form.get('password') ?? '') }
    );
  };

  return (
    <AuthShell
      title="Create your account"
      sub="Free plan, no credit card. Connect your ad accounts to your AI in two minutes."
      error={signup.isError ? errorMessage(signup.error) : null}
    >
      <SocialButtons providers={authProviders} next={next} verb="Sign up" />
      <form onSubmit={submit}>
        <Field id="email" label="Work email" type="email" required autoComplete="email" placeholder="you@company.com" />
        <PasswordField
          id="password"
          label="Password"
          required
          minLength={8}
          autoComplete="new-password"
          placeholder="At least 8 characters"
        />
        <Button type="submit" size="lg" block className="mt-18" disabled={signup.isPending}>
          Create account
        </Button>
      </form>
      <p className="small faint center mt-12">
        By creating an account you agree to the{' '}
        <a href="/terms" target="_blank" rel="noopener noreferrer">
          Terms of service
        </a>{' '}
        and{' '}
        <a href="/privacy" target="_blank" rel="noopener noreferrer">
          Privacy policy
        </a>
        .
      </p>
      <p className="small muted center mt-8">
        Already have an account? <Link to={`/login?next=${encodeURIComponent(next)}`}>Log in</Link>
      </p>
      <div className="auth-points">
        {POINTS.map((p) => (
          <span key={p}>
            <Icon name="check" size={14} /> {p}
          </span>
        ))}
      </div>
    </AuthShell>
  );
}
