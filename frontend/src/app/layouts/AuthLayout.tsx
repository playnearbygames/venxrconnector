import { Outlet } from 'react-router';
import { Shell } from './Shell.tsx';

/** Log in, sign up, password reset, email confirmation and the MCP consent screen. */
export default function AuthLayout() {
  return (
    <Shell site={false}>
      <Outlet />
    </Shell>
  );
}
