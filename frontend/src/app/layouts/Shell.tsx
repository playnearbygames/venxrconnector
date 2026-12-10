import { useEffect, type ReactNode } from 'react';
import { useLocation } from 'react-router';
import { useMe } from '../../api/auth.ts';
import { FlashFromQuery } from '../../components/Flash.tsx';
import { useIsClient } from '../../lib/useIsClient.ts';
import { Footer } from '../Footer.tsx';
import { Header } from '../Header.tsx';

/** Scrolls to #hash targets after client-side navigation, and to the top on a new page. */
function useScrollOnNavigate() {
  const { pathname, hash } = useLocation();
  useEffect(() => {
    if (hash) {
      document.getElementById(decodeURIComponent(hash.slice(1)))?.scrollIntoView();
      return;
    }
    window.scrollTo(0, 0);
  }, [pathname, hash]);
}

/** Header, flash messages from ?msg= / ?err=, page content and footer. */
export function Shell({ site, banner, children }: { site: boolean; banner?: ReactNode; children: ReactNode }) {
  const me = useMe();
  // Pre-rendered pages are rendered signed-out; the signed-in header appears once the page is interactive.
  const isClient = useIsClient();
  useScrollOnNavigate();
  return (
    <>
      <Header user={isClient ? me.data : undefined} site={site} />
      {banner}
      <FlashFromQuery />
      <main>{children}</main>
      <Footer />
    </>
  );
}
