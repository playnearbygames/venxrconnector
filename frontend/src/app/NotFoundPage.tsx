import { ButtonLink } from '../components/Button.tsx';
import { useHead } from '../lib/head.tsx';

export function NotFoundPage() {
  useHead('Page not found');
  return (
    <div className="auth-wrap">
      <div className="card auth-card">
        <h1>Page not found</h1>
        <p className="muted small">That page doesn’t exist or has moved.</p>
        <ButtonLink size="lg" block className="mt-18" to="/">
          Go to the home page
        </ButtonLink>
      </div>
    </div>
  );
}
