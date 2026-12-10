import { useState } from 'react';
import { Link } from 'react-router';
import { useMeta } from '../../api/public.ts';
import { usePlatforms } from '../../api/platforms.ts';
import type { ConnectorPlatform, PlatformKind, PlatformList } from '../../api/types.ts';
import { FilterChips } from '../../components/FilterChips.tsx';
import { PageHead } from '../../components/PageHead.tsx';
import { QueryState } from '../../components/QueryState.tsx';
import { plural } from '../../lib/format.ts';
import { useHead } from '../../lib/head.tsx';
import { PlatformLogo } from './PlatformLogo.tsx';
import { PlatformStatus } from './PlatformStatus.tsx';

type Show = 'all' | 'connected' | PlatformKind;

function Tile({ p }: { p: ConnectorPlatform }) {
  const n = p.connection?.accounts.length ?? 0;
  return (
    <Link className="platform-tile" to={`/dashboard/platforms/${p.key}`}>
      <div className="platform-tile-head">
        <PlatformLogo p={p} />
        <PlatformStatus p={p} />
      </div>
      <b>{p.name}</b>
      <p className="small muted">{p.about}</p>
      <div className="small faint platform-tile-foot">
        {p.connection
          ? `${n} ${plural(n, p.accountWord)}`
          : !p.configured
            ? 'Coming soon'
            : p.connect === 'oauth'
              ? 'Sign in'
              : p.tokenLabel}
        {p.tools > 0 && ` · ${p.tools} tools`}
      </div>
    </Link>
  );
}

function Catalog({ list }: { list: PlatformList }) {
  const [show, setShow] = useState<Show>('all');
  const [q, setQ] = useState('');
  const kinds = Object.keys(list.kindTitles) as PlatformKind[];
  const connected = list.platforms.filter((p) => p.connection).length;
  const needle = q.trim().toLowerCase();
  const visible = list.platforms.filter(
    (p) =>
      (show === 'all' || (show === 'connected' ? !!p.connection : p.kind === show)) &&
      (!needle || `${p.name} ${p.about}`.toLowerCase().includes(needle)),
  );

  return (
    <div className="container">
      <PageHead
        title="Platforms"
        sub={`${list.platforms.length} platforms beyond Meta and Google Ads. Connect one and your AI gets its tools, limited to the accounts you enable.`}
      />
      <div className="filters mb-16">
        <input
          className="input"
          type="search"
          placeholder="Search platforms"
          aria-label="Search platforms"
          value={q}
          onChange={(e) => setQ(e.target.value)}
        />
        <FilterChips
          label="Filter platforms"
          value={show}
          onChange={setShow}
          options={[
            { key: 'all', label: 'All' },
            { key: 'connected', label: `Connected (${connected})` },
            ...kinds.map((k) => ({ key: k, label: list.kindTitles[k] })),
          ]}
        />
      </div>
      {kinds.map((kind) => {
        // Ready-to-connect platforms first; coming-soon ones after them.
        const group = visible.filter((p) => p.kind === kind).sort((a, b) => Number(b.configured) - Number(a.configured));
        if (!group.length) return null;
        return (
          <section key={kind} className="mb-24">
            <h2 className="section-title">{list.kindTitles[kind]}</h2>
            <div className="platform-grid">
              {group.map((p) => (
                <Tile key={p.key} p={p} />
              ))}
            </div>
          </section>
        );
      })}
      {!visible.length && <div className="empty">No platform matches.</div>}
    </div>
  );
}

/** /dashboard/platforms: every connector, grouped by kind, with search and filters. */
export default function PlatformsPage() {
  const { brand } = useMeta();
  useHead(`Platforms · ${brand}`);
  const list = usePlatforms();
  return <QueryState query={list}>{(l) => <Catalog list={l} />}</QueryState>;
}
