/// <reference types="vitest/config" />
import { defineConfig, loadEnv, type ProxyOptions } from 'vite';
import react from '@vitejs/plugin-react';
import { themePlugin } from './vite.theme-plugin.ts';

/** Where FastAPI runs in development (BACKEND_URL overrides, e.g. when :8000 is taken). */
const BACKEND = process.env.BACKEND_URL ?? 'http://localhost:8000';

/**
 * Backend paths the dev server forwards to FastAPI. /auth is limited to the provider redirects
 * (/auth/{provider}/start|callback); the JSON auth API lives under /api.
 */
const PROXIED = [
  '/api',
  '^/auth/[^/]+/(start|callback)',
  '/connect',
  '/oauth/meta',
  '/oauth/google',
  '/oauth/callback', // sign-in return for every platform in backend/tools/connectors
  '/mcp',
  '/.well-known',
  '/register',
  '/authorize',
  '/token',
  '/revoke',
  '/webhooks',
  '/meta/data-deletion',
  '/health',
];

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), 'VITE_');
  const proxy: Record<string, ProxyOptions> = Object.fromEntries(
    PROXIED.map((path) => [path, { target: BACKEND, changeOrigin: false, xfwd: true }]),
  );
  return {
    plugins: [react(), themePlugin(env.VITE_PALETTE)],
    server: { port: 5173, strictPort: true, proxy },
    preview: { port: 4173 },
    build: { sourcemap: false, target: 'es2022' },
    test: {
      environment: 'jsdom',
      globals: true,
      setupFiles: ['./src/test/setup.ts'],
      css: false,
    },
  };
});
