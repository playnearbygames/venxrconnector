import type { ReactNode } from 'react';
import { NavLink } from 'react-router';
import { useMeta } from '../../api/public.ts';
import { PageHead } from '../../components/PageHead.tsx';
import { useHead } from '../../lib/head.tsx';

/** The admin panel's frame: page head, the section tabs (as on the legacy panel) and the page body. */

const TABS: [string, string][] = [
  ['/admin', 'Overview'],
  ['/admin/users', 'Users'],
  ['/admin/connections', 'Connections'],
  ['/admin/usage', 'Usage'],
  ['/admin/calls', 'All calls'],
  ['/admin/billing', 'Billing'],
  ['/admin/apps', 'AI apps'],
  ['/admin/system', 'System'],
];

/** Page head, the admin tab bar and the page body. `tabs={false}` for pages outside the tabs (a call's trace). */
export function AdminShell({
  title,
  sub,
  right,
  tabs = true,
  children,
}: {
  title: string;
  sub: ReactNode;
  right?: ReactNode;
  tabs?: boolean;
  children: ReactNode;
}) {
  const { brand } = useMeta();
  useHead(title === 'Admin' ? `Admin · ${brand}` : `${title} · Admin · ${brand}`);
  return (
    <div className="container pb-40">
      <PageHead title={title} sub={sub} right={right} />
      {tabs && (
        <nav className="admin-tabs" aria-label="Admin sections">
          {TABS.map(([to, label]) => (
            <NavLink key={to} to={to} end={to === '/admin'} className={({ isActive }) => (isActive ? 'on' : undefined)}>
              {label}
            </NavLink>
          ))}
        </nav>
      )}
      {children}
    </div>
  );
}
