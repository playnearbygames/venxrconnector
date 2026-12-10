import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { createBrowserRouter, RouterProvider } from 'react-router';
import 'virtual:theme.css';
import './styles/index.css';
import { routes } from './app/routes.tsx';
import { isApiError } from './api/client.ts';
import { HeadProvider } from './lib/head.tsx';

const queryClient = new QueryClient({
  defaultOptions: {
    // 4xx answers are final (not signed in, not found, refused): only retry network and server errors.
    queries: { retry: (n, e) => n < 2 && !(isApiError(e) && e.status < 500), refetchOnWindowFocus: false },
  },
});

const root = document.getElementById('root');
if (!root) throw new Error('#root missing from index.html');

createRoot(root).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <HeadProvider>
        <RouterProvider router={createBrowserRouter(routes)} />
      </HeadProvider>
    </QueryClientProvider>
  </StrictMode>,
);
