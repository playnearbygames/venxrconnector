import { createContext, useContext, useEffect, type ReactNode } from 'react';
import { DEFAULT_DESCRIPTION } from './site.ts';

/**
 * Per-page <title> and meta description. In the browser it updates document.head; during pre-rendering the
 * server passes a collector, and scripts/prerender.mjs writes what it collected into the static HTML.
 */

export interface HeadData {
  title: string;
  description: string;
}

export class HeadCollector {
  data: HeadData | null = null;
  set(data: HeadData) {
    this.data = data;
  }
}

const HeadContext = createContext<HeadCollector | null>(null);

export function HeadProvider({ collector, children }: { collector?: HeadCollector; children: ReactNode }) {
  return <HeadContext.Provider value={collector ?? null}>{children}</HeadContext.Provider>;
}

function setDescription(content: string) {
  let el = document.head.querySelector<HTMLMetaElement>('meta[name="description"]');
  if (!el) {
    el = document.createElement('meta');
    el.name = 'description';
    document.head.append(el);
  }
  el.content = content;
}

export function useHead(title: string, description: string = DEFAULT_DESCRIPTION) {
  const collector = useContext(HeadContext);
  // Server render only (effects don't run there); the collector is a per-render object owned by the caller.
  collector?.set({ title, description });
  useEffect(() => {
    document.title = title;
    setDescription(description);
  }, [title, description]);
}
