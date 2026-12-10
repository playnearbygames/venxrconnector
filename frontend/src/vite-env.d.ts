/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_PALETTE?: string;
  readonly VITE_PUBLIC_URL?: string;
  readonly VITE_BRAND?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}

declare module 'virtual:theme.css';
