import { useSyncExternalStore } from 'react';

const noop = () => () => {};

/**
 * false during server rendering and hydration, true afterwards. Lets pre-rendered pages show request-specific
 * things (query-string messages, the signed-in user) without a hydration mismatch.
 */
export const useIsClient = () =>
  useSyncExternalStore(
    noop,
    () => true,
    () => false,
  );
