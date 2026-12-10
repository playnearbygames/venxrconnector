import { useRef } from 'react';
import { Link, NavLink, useNavigate } from 'react-router';
import { useLogout } from '../api/auth.ts';
import type { User } from '../api/types.ts';
import { Logo } from '../components/BrandIcon.tsx';
import { Button, ButtonLink } from '../components/Button.tsx';
import { Icon } from '../components/Icon.tsx';
import { useMeta } from '../api/public.ts';

const linkClass = (extra = '') => ({ isActive }: { isActive: boolean }) =>
  ['link', extra, isActive && 'active'].filter(Boolean).join(' ');

/** Public site links. Hash links ("/#product") are never "active". */
function SiteLinks() {
  return (
    <>
      <Link className="link hide-sm" to="/#product">
        Product
      </Link>
      <Link className="link hide-md" to="/#quickstart">
        Quickstart
      </Link>
      <NavLink className={linkClass('hide-sm')} to="/docs">
        Docs
      </NavLink>
      <NavLink className={linkClass()} to="/pricing">
        Pricing
      </NavLink>
      <NavLink className={linkClass('hide-md')} to="/security">
        Security
      </NavLink>
    </>
  );
}

/** Phones: the site links collapse into a menu. */
function MobileMenu({ signedIn }: { signedIn: boolean }) {
  const ref = useRef<HTMLDetailsElement>(null);
  const close = () => ref.current?.removeAttribute('open');
  return (
    <details className="mnav" ref={ref}>
      <summary aria-label="Menu">
        <Icon name="menu" size={18} />
      </summary>
      <div className="panel" onClick={close}>
        <Link to="/#product">Product</Link>
        <Link to="/#quickstart">Quickstart</Link>
        <Link to="/docs">Docs</Link>
        <Link to="/pricing">Pricing</Link>
        <Link to="/security">Security</Link>
        <hr />
        {signedIn ? (
          <Link to="/dashboard">Open dashboard</Link>
        ) : (
          <>
            <Link to="/login">Log in</Link>
            <Link to="/signup">Start free</Link>
          </>
        )}
      </div>
    </details>
  );
}

function UserChip({ user }: { user: User }) {
  const logout = useLogout();
  const navigate = useNavigate();
  const initial = (user.name || user.email).charAt(0).toUpperCase();
  return (
    <div className="user-chip">
      <Link className="avatar" to="/dashboard/account" title={`${user.email}: account settings`}>
        {user.avatarUrl ? <img src={user.avatarUrl} alt="" referrerPolicy="no-referrer" /> : initial}
      </Link>
      <Button
        variant="ghost"
        size="sm"
        title="Log out"
        aria-label="Log out"
        disabled={logout.isPending}
        onClick={() => logout.mutate(undefined, { onSuccess: () => navigate('/') })}
      >
        <Icon name="logout" size={14} />
      </Button>
    </div>
  );
}

/** App navigation: links scroll sideways on phones, the account chip stays put. */
function AppNav({ user }: { user: User }) {
  return (
    <nav className="nav">
      <div className="nav-scroll">
        <NavLink className={linkClass()} to="/dashboard" end>
          Overview
        </NavLink>
        <NavLink className={linkClass()} to="/dashboard/platforms">
          Platforms
        </NavLink>
        <NavLink className={linkClass()} to="/dashboard/accounts">
          Accounts
        </NavLink>
        <NavLink className={linkClass()} to="/dashboard/activity">
          Activity
        </NavLink>
        <NavLink className={linkClass()} to="/dashboard/billing">
          Billing
        </NavLink>
        <NavLink className={linkClass()} to="/dashboard/account">
          Account
        </NavLink>
        {user.isAdmin && (
          <NavLink className={linkClass()} to="/admin">
            Admin
          </NavLink>
        )}
      </div>
      <UserChip user={user} />
    </nav>
  );
}

/**
 * Site header. `site` pages (marketing) show the site nav even to signed-in users; app pages show the app nav.
 * `user` is undefined while unknown (pre-rendered HTML, first render), which shows the signed-out site nav.
 */
export function Header({ user, site }: { user: User | null | undefined; site: boolean }) {
  const { brand } = useMeta();
  let nav;
  if (user && !site) nav = <AppNav user={user} />;
  else if (user)
    nav = (
      <nav className="nav">
        <SiteLinks />
        <span className="sep" />
        <ButtonLink variant="dark" size="sm" className="hide-sm" to="/dashboard">
          Open dashboard
        </ButtonLink>
        <MobileMenu signedIn />
      </nav>
    );
  else
    nav = (
      <nav className="nav">
        <SiteLinks />
        <span className="sep" />
        <Link className="link site-only" to="/login">
          Log in
        </Link>
        <ButtonLink variant="dark" size="sm" to="/signup">
          Start free
        </ButtonLink>
        <MobileMenu signedIn={false} />
      </nav>
    );
  return (
    <header className="site-header">
      <div className="container">
        <Link className="brand" to="/">
          <Logo />
          <span>{brand}</span>
          <span className="tag">Ads MCP</span>
        </Link>
        {nav}
      </div>
    </header>
  );
}
