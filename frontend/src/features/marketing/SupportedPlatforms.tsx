import type { Meta, PublicPlatform } from '../../api/types.ts';
import { BrandIcon } from '../../components/BrandIcon.tsx';
import { platformCount, toolTotal } from '../../lib/site.ts';
import { PlatformLogo } from '../platforms/PlatformLogo.tsx';

/** Home page: every platform the AI can work with, grouped by kind, each with its tool count. The list comes
 * from the server (GET /api/v1/meta), so a new connector shows up here without a frontend change. */
export function SupportedPlatforms({ meta }: { meta: Meta }) {
  const others = meta.platforms ?? [];
  const groups = new Map<string, PublicPlatform[]>();
  // Available platforms first in each group, coming-soon ones after.
  const ordered = [...others].sort((a, b) => Number(b.available) - Number(a.available));
  for (const p of ordered) groups.set(p.kindTitle, [...(groups.get(p.kindTitle) ?? []), p]);
  const core = [
    { key: 'meta', name: 'Meta Ads', icon: 'meta' as const, tools: meta.toolCounts.meta },
    ...(meta.googleEnabled
      ? [{ key: 'google', name: 'Google Ads', icon: 'googleads' as const, tools: meta.toolCounts.google }]
      : []),
  ];

  return (
    <section className="section section-divided" id="platforms">
      <div className="container">
        <div className="section-head">
          <span className="pill">Supported platforms</span>
          <h2>
            {platformCount(meta)} platforms, {toolTotal(meta)} tools
          </h2>
          <p>
            Ad platforms, analytics, attribution, brand safety, commerce and SEO. Connect the ones you use; your AI
            gets their tools, limited to the accounts you enable.
          </p>
        </div>
        <div className="platform-groups">
          <div className="platform-group">
            <h3 className="section-title">Meta and Google</h3>
            <div className="strip">
              {core.map((p) => (
                <span className="item" key={p.key}>
                  <BrandIcon name={p.icon} size={20} />
                  {p.name}
                  {p.tools > 0 && <span className="faint">{p.tools} tools</span>}
                </span>
              ))}
            </div>
          </div>
          {[...groups].map(([title, list]) => (
            <div className="platform-group" key={title}>
              <h3 className="section-title">{title}</h3>
              <div className="strip">
                {list.map((p) => (
                  <span className={p.available === false ? 'item soon' : 'item'} key={p.key} title={p.about}>
                    <PlatformLogo p={p} size={20} />
                    {p.name}
                    {p.available === false ? (
                      <span className="faint">coming soon</span>
                    ) : (
                      p.tools > 0 && <span className="faint">{p.tools} tools</span>
                    )}
                  </span>
                ))}
              </div>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}
