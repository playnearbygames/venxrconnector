import { Outlet } from 'react-router';
import { Shell } from './Shell.tsx';

/** Public marketing and legal pages (pre-rendered). Signed-in visitors still see the site navigation. */
export function SiteLayout() {
  return (
    <Shell site>
      <Outlet />
    </Shell>
  );
}
