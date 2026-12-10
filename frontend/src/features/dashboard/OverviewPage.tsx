import { useDashboard } from '../../api/dashboard.ts';
import { useMeta } from '../../api/public.ts';
import type { Dashboard } from '../../api/types.ts';
import { Icon } from '../../components/Icon.tsx';
import { PageHead } from '../../components/PageHead.tsx';
import { QueryState } from '../../components/QueryState.tsx';
import { useHead } from '../../lib/head.tsx';
import { plural } from '../../lib/format.ts';
import { LinkCard } from './LinkCard.tsx';
import { MorePlatformsCard } from './MorePlatformsCard.tsx';
import { PlatformCard } from './PlatformCard.tsx';
import { AppsCard, PlanUsageCard, PrivacyCard, ToolsCard, TryAskingCard } from './SideCards.tsx';
import { UsageCard } from './UsageCard.tsx';

function ProgressStep({ n, title, sub, done, current }: { n: number; title: string; sub: string; done: boolean; current: boolean }) {
  return (
    <div className={['pstep', done ? 'done' : current && 'current'].filter(Boolean).join(' ')}>
      <span className="dot">{done ? <Icon name="check" size={14} /> : n}</span>
      <div>
        <b>{title}</b>
        <span>{sub}</span>
      </div>
    </div>
  );
}

function Overview({ d, brand }: { d: Dashboard; brand: string }) {
  const metaOk = d.connections.meta?.status === 'active';
  const googleOk = d.googleEnabled && d.connections.google?.status === 'active';
  const others = (d.platforms ?? []).filter((p) => p.connection?.status === 'active');
  const connected = metaOk || googleOk || others.length > 0;
  const used = d.usage.total > 0;
  const platforms = d.googleEnabled ? 'Meta, Google Ads or another platform' : 'Meta Ads or another platform';
  const named = [metaOk && 'Meta', googleOk && 'Google', ...others.slice(0, 2).map((p) => p.name)].filter(Boolean);
  const extra = others.length > 2 ? ` + ${others.length - 2} more` : '';
  const connectedLabel = named.join(' + ') + extra;

  return (
    <div className="container">
      <PageHead
        title="Overview"
        sub={`Connect ${platforms}, add the server to your AI, and start asking about your campaigns.`}
      />
      <div className="progress">
        <ProgressStep
          n={1}
          title={`Connect ${platforms}`}
          sub={
            connected
              ? `Connected: ${connectedLabel}`
              : 'Connect at least one platform'
          }
          done={connected}
          current={!connected}
        />
        <ProgressStep
          n={2}
          title="Connect your AI"
          sub="Server URL or private link below"
          done={used}
          current={connected && !used}
        />
        <ProgressStep
          n={3}
          title="Ask your AI"
          sub={used ? `${d.usage.total} ${plural(d.usage.total, 'request')} so far` : 'Waiting for first request'}
          done={used}
          current={false}
        />
      </div>

      <div className="dash">
        <div className="col">
          <PlatformCard platform="meta" conn={d.connections.meta} configured={d.metaConfigured} />
          {d.googleEnabled && <PlatformCard platform="google" conn={d.connections.google} configured={d.googleConfigured} />}
          {(d.platforms ?? []).length > 0 && <MorePlatformsCard platforms={d.platforms} />}
          <LinkCard serverUrl={d.serverUrl} privateLink={d.privateLink} connected={connected} brand={brand} />
          <UsageCard usage={d.usage} platforms={d.platforms} />
        </div>
        <aside className="col">
          <PlanUsageCard plan={d.plan} used={d.usage.thisMonth} enabledAccounts={d.usage.enabledAccounts} />
          <AppsCard apps={d.oauthApps} serverUrl={d.serverUrl} />
          <TryAskingCard googleEnabled={d.googleEnabled} />
          <ToolsCard meta={d.tools.meta} google={d.tools.google} googleEnabled={d.googleEnabled} />
          <PrivacyCard googleEnabled={d.googleEnabled} />
        </aside>
      </div>
    </div>
  );
}

export default function OverviewPage() {
  const { brand } = useMeta();
  const dashboard = useDashboard();
  useHead(`Overview · ${brand}`);
  return (
    <QueryState query={dashboard}>{(d) => <Overview d={d} brand={brand} />}</QueryState>
  );
}
