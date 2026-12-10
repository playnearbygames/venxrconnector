import type { ReactNode } from 'react';
import { Logo } from '../../components/BrandIcon.tsx';
import { ButtonLink } from '../../components/Button.tsx';
import { Flash } from '../../components/Flash.tsx';

/** Centred card used by every auth page and the consent screen. */
export function AuthShell({
  title,
  sub,
  className,
  error,
  children,
}: {
  title: ReactNode;
  sub?: ReactNode;
  className?: string;
  /** Error from the last submit, shown above the form. */
  error?: string | null;
  children?: ReactNode;
}) {
  return (
    <div className="auth-wrap">
      <div className={['card auth-card', className].filter(Boolean).join(' ')}>
        <Logo />
        <h1>{title}</h1>
        {sub && <p className="muted small">{sub}</p>}
        {error && <Flash kind="err">{error}</Flash>}
        {children}
      </div>
    </div>
  );
}

/** Expired or invalid email link. */
export function LinkProblem({ title, message, href, label }: { title: string; message: string; href: string; label: string }) {
  return (
    <AuthShell title={title} sub={message}>
      <ButtonLink size="lg" block className="mt-18" to={href}>
        {label}
      </ButtonLink>
    </AuthShell>
  );
}
