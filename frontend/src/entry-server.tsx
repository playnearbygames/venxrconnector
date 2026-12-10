import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { StrictMode } from 'react';
import { renderToString } from 'react-dom/server';
import { createStaticHandler, createStaticRouter, StaticRouterProvider } from 'react-router';
import { routes } from './app/routes.tsx';
import { HeadCollector, HeadProvider, type HeadData } from './lib/head.tsx';

/** The public pages scripts/prerender.mjs writes as static HTML (the dashboard is rendered in the browser). */
export const PRERENDER_PATHS = [
  '/',
  '/pricing',
  '/docs',
  '/security',
  '/privacy',
  '/terms',
  '/refunds',
  '/contact',
  '/data-deletion',
];

/** Renders one public page with the build-time defaults (lib/site.ts); nothing is fetched. */
export async function render(path: string): Promise<{ html: string; head: HeadData | null }> {
  const handler = createStaticHandler(routes);
  const context = await handler.query(new Request(`http://prerender${path}`));
  if (context instanceof Response) throw new Error(`${path} redirected while pre-rendering`);
  const router = createStaticRouter(handler.dataRoutes, context);
  const head = new HeadCollector();
  // No network during the build: queries keep their placeholder data.
  const queryClient = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } });
  const html = renderToString(
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <HeadProvider collector={head}>
          <StaticRouterProvider router={router} context={context} hydrate={false} />
        </HeadProvider>
      </QueryClientProvider>
    </StrictMode>,
  );
  return { html, head: head.data };
}
