import type { FormEvent } from 'react';
import { useSearchParams } from 'react-router';
import { usePlatforms } from '../../api/platforms.ts';
import { platformName } from '../../lib/format.ts';

/** Platform names and URL filters shared by the call logs (Activity, admin calls) and the other admin lists. */

/**
 * Every platform a page can name: Meta and Google Ads (served by venxr itself) plus every connector platform the
 * API lists. `name(key)` falls back to the key for anything unknown.
 */
export function usePlatformNames() {
  const list = usePlatforms().data?.platforms;
  const all: { key: string; name: string }[] = [
    { key: 'meta', name: platformName('meta') },
    { key: 'google', name: platformName('google') },
    ...(list ?? []).filter((p) => p.key !== 'meta' && p.key !== 'google').map((p) => ({ key: p.key, name: p.name })),
  ];
  const name = (key: string | null | undefined) => (key ? (all.find((p) => p.key === key)?.name ?? key) : '—');
  return { all, name };
}

/**
 * Filters that live in the URL (?q=&plan=…), so links like /admin/calls?status=error work. The form is
 * uncontrolled: `formKey` remounts it when the URL changes (pages add the platform count, so a remembered platform
 * is selected once the list has loaded), and `onSubmit` writes its fields back to the URL.
 */
export function useUrlFilters<K extends string>(names: readonly K[]) {
  const [params, setParams] = useSearchParams();
  const filters: Partial<Record<K, string>> = {};
  for (const n of names) {
    const v = params.get(n)?.trim();
    if (v) filters[n] = v.slice(0, 200);
  }
  const onSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const data = new FormData(e.currentTarget);
    const next = new URLSearchParams();
    for (const n of names) {
      const v = String(data.get(n) ?? '').trim();
      if (v) next.set(n, v);
    }
    setParams(next);
  };
  const formKey = names.map((n) => params.get(n) ?? '').join('\u0000');
  return { filters, onSubmit, formKey, active: Object.keys(filters).length > 0 };
}

/** <option>s for a platform filter. */
export function PlatformOptions({ all, label = (n) => n }: { all: { key: string; name: string }[]; label?: (name: string) => string }) {
  return (
    <>
      {all.map((p) => (
        <option key={p.key} value={p.key}>
          {label(p.name)}
        </option>
      ))}
    </>
  );
}
