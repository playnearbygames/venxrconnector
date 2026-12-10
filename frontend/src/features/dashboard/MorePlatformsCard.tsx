import { Link } from 'react-router';
import type { ConnectorPlatform } from '../../api/types.ts';
import { Badge } from '../../components/Badge.tsx';
import { ButtonLink } from '../../components/Button.tsx';
import { Card, CardBody, CardHead } from '../../components/Card.tsx';
import { PlatformLogo } from '../platforms/PlatformLogo.tsx';
import { PlatformStatus } from '../platforms/PlatformStatus.tsx';

/** Overview summary of the platforms beyond Meta and Google: the connected ones, and a way to the rest. */
export function MorePlatformsCard({ platforms }: { platforms: ConnectorPlatform[] }) {
  const connected = platforms.filter((p) => p.connection);
  const suggested = platforms.filter((p) => !p.connection && p.configured).slice(0, Math.max(0, 6 - connected.length));
  return (
    <Card>
      <CardHead
        title="More platforms"
        icon="plug"
        right={<Badge tone={connected.length ? 'ok' : undefined}>{connected.length} connected</Badge>}
      />
      <CardBody>
        <p className="small muted">
          {platforms.length} more platforms: DV360, LinkedIn, Amazon, GA4, Shopify and others. Connect one and your AI
          gets its tools, named after it (for example <code>linkedin_ads_run_report</code>).
        </p>
        <ul className="platform-list">
          {[...connected, ...suggested].map((p) => (
            <li key={p.key} className="platform-row">
              <Link className="platform-row-main platform-row-link" to={`/dashboard/platforms/${p.key}`}>
                <PlatformLogo p={p} size={28} />
                <div>
                  <b>{p.name}</b>
                  <div className="small faint">{p.about}</div>
                </div>
                <PlatformStatus p={p} />
              </Link>
            </li>
          ))}
        </ul>
        <ButtonLink className="mt-12" variant="ghost" size="sm" to="/dashboard/platforms">
          See all {platforms.length} platforms
        </ButtonLink>
      </CardBody>
    </Card>
  );
}
