import type { ReactNode } from 'react';
import type { Meta } from '../../../api/types.ts';

/** Legal pages are templates: have them reviewed by a lawyer before launch. */
export const LEGAL_UPDATED = '29 November 2026';

/** Single-column prose page ("Security", legal pages). */
export function ProsePage({ children }: { children: ReactNode }) {
  return (
    <div className="container doc doc-single">
      <article className="prose prose-centered">{children}</article>
    </div>
  );
}

export function LegalShell({ title, children }: { title: string; children: ReactNode }) {
  return (
    <ProsePage>
      <span className="pill">Legal</span>
      <h1 className="mt-16">{title}</h1>
      <p className="updated">Last updated {LEGAL_UPDATED}</p>
      {children}
    </ProsePage>
  );
}

/** "Legal name, address" for the policies. */
export const entity = (m: Meta) => `${m.legalName || m.brand}${m.address ? `, ${m.address}` : ''}`;

export function SupportLink({ email }: { email: string }) {
  return <a href={`mailto:${email}`}>{email}</a>;
}
