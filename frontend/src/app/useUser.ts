import { useOutletContext } from 'react-router';
import type { User } from '../api/types.ts';

/** The signed-in user inside AppLayout / AdminLayout (they only render their pages once it is known). */
export const useUser = () => useOutletContext<User>();
