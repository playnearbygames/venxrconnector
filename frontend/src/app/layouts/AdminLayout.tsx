import { Outlet } from 'react-router';
import { RequireAdmin, RequireUser } from '../guards.tsx';
import { Shell } from './Shell.tsx';

/** /admin/*: signed-in admins only; everyone else gets the 404 page. Pages read the admin with useUser(). */
export default function AdminLayout() {
  return (
    <RequireUser>
      {(user) => (
        <Shell site={false}>
          <RequireAdmin user={user}>
            <Outlet context={user} />
          </RequireAdmin>
        </Shell>
      )}
    </RequireUser>
  );
}
