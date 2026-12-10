import { Fragment, type ReactNode } from 'react';
import { Link } from 'react-router';
import { useRevokeApp } from '../../api/dashboard.ts';
import { errorMessage } from '../../api/client.ts';
import type { OAuthApp, PlanSummary } from '../../api/types.ts';
import { Button, ButtonLink } from '../../components/Button.tsx';
import { Card, CardTitle } from '../../components/Card.tsx';
import { useCopy } from '../../components/CopyButton.tsx';
import { Icon } from '../../components/Icon.tsx';
import { MeterRow } from '../../components/Meter.tsx';
import { num, timeAgo } from '../../lib/format.ts';
import { useNotify } from '../../lib/notify.ts';

/** Calls used this month against the plan (and enabled ad accounts, when known). */
export function PlanUsageCard({
  plan,
  used,
  enabledAccounts,
  note,
}: {
  plan: PlanSummary;
  used: number;
  enabledAccounts: number | null;
  /** Extra line under the reset note (the billing page says which calls count). */
  note?: ReactNode;
}) {
  const pct = Math.min(100, Math.round((used / Math.max(1, plan.calls)) * 100));
  const apct = enabledAccounts === null ? 0 : Math.min(100, Math.round((enabledAccounts / Math.max(1, plan.accounts)) * 100));
  const top = plan.id === 'agency';
  return (
    <Card pad>
      <div className="split-row center-y">
        <CardTitle>{plan.name} plan</CardTitle>
        <ButtonLink variant="ghost" size="sm" to={top ? '/dashboard/billing' : '/pricing'}>
          {top ? 'Manage' : 'Upgrade'}
        </ButtonLink>
      </div>
      {plan.subscriptionStatus === 'past_due' && (
        <div className="note note-danger">
          <Icon name="alert" />
          <span>Your last payment failed. Update your card on the billing page to keep your plan.</span>
        </div>
      )}
      <MeterRow label="Tool calls this month" value={`${num(used)} / ${num(plan.calls)}`} pct={pct} />
      {enabledAccounts !== null && (
        <MeterRow label="Ad accounts enabled" value={`${enabledAccounts} / ${plan.accounts}`} pct={apct} tone={false} />
      )}
      <p className="small faint mt-12">
        {pct >= 100
          ? 'Limit reached: calls are blocked until the 1st (UTC) or until you upgrade.'
          : 'Resets on the 1st of each month (UTC).'}
      </p>
      {note && <p className="small faint mt-4">{note}</p>}
    </Card>
  );
}

export function AppsCard({ apps, serverUrl }: { apps: OAuthApp[]; serverUrl: string }) {
  const revoke = useRevokeApp();
  const notify = useNotify();
  const onRevoke = (clientId: string) => {
    if (!window.confirm('Revoke access for this app?')) return;
    revoke.mutate(clientId, {
      onSuccess: () => notify.ok('App access revoked.'),
      onError: (e) => notify.err(errorMessage(e)),
    });
  };
  return (
    <Card pad>
      <CardTitle className="mb-6">Connected AI apps</CardTitle>
      <p className="small muted mb-12">Apps you approved with the Connect button (OAuth).</p>
      {apps.length ? (
        <div className="list">
          {apps.map((a) => (
            <div key={a.clientId} className="split-row center-y">
              <div>
                <b className="small">{a.clientName || 'MCP client'}</b>
                <div className="small faint">used {timeAgo(a.lastUsedAt)}</div>
              </div>
              <Button variant="danger" size="sm" disabled={revoke.isPending} onClick={() => onRevoke(a.clientId)}>
                Revoke
              </Button>
            </div>
          ))}
        </div>
      ) : (
        <p className="small faint">
          None yet. Add <code>{serverUrl}</code> as a connector in Claude or ChatGPT.
        </p>
      )}
    </Card>
  );
}

function PromptButton({ text }: { text: string }) {
  const { copied, copy } = useCopy();
  return (
    <button className="prompt" type="button" onClick={() => void copy(text)}>
      <span>{text}</span>
      <span className="label small faint">{copied ? 'Copied!' : <Icon name="copy" size={14} />}</span>
    </button>
  );
}

const META_PROMPTS = [
  'How did my Meta campaigns perform in the last 7 days?',
  'Which ads have the highest cost per result this month?',
  'Compare this week vs last week for my top campaign',
  'Show the targeting of my best-performing ad set',
  'Draft a new traffic campaign, but ask me before creating it',
];
const GOOGLE_PROMPTS = ['List my enabled Google Ads campaigns', 'Compare my Meta and Google Ads campaign budgets'];

export function TryAskingCard({ googleEnabled }: { googleEnabled: boolean }) {
  const prompts = googleEnabled ? [...META_PROMPTS.slice(0, 3), ...GOOGLE_PROMPTS] : META_PROMPTS;
  return (
    <Card pad>
      <CardTitle className="mb-6">Try asking</CardTitle>
      <p className="small muted mb-14">Click to copy, then paste into your assistant.</p>
      <div className="list">
        {prompts.map((q) => (
          <PromptButton key={q} text={q} />
        ))}
      </div>
    </Card>
  );
}

/** Groups tool names for the "Your tools" card; the first matching group wins. */
const TOOL_GROUPS: { label: string; test: (n: string) => boolean }[] = [
  {
    label: 'Create & edit (asks first)',
    test: (n) => /_(create|update|upload|reserve|pause|enable|remove|add|set|apply|dismiss|attach|link)(_|$)/.test(n),
  },
  { label: 'Performance insights & reports', test: (n) => /insights|report|performance|impression|quality|rollup|top_|gaql/.test(n) },
  { label: 'Targeting, keywords & audiences', test: (n) => /search|interest|targeting|audience|locale|validate|keyword|geo|language/.test(n) },
  { label: 'Pages, posts & lead forms', test: (n) => /page|post|lead/.test(n) },
  { label: 'Accounts, campaigns, ad groups & ads', test: () => true },
];

/** Built-in single tools, shown while the full toolkit hasn't reported its tools. */
const TOOL_DOCS = {
  meta: {
    name: 'meta_get_campaigns',
    blurb: 'Every campaign in your Meta ad accounts, grouped by account.',
    fields: [
      'Name, status & delivery status',
      'Objective, buying type & bid strategy',
      'Daily / lifetime budget & remaining',
      'Start, stop & last-updated dates',
    ],
  },
  google: {
    name: 'google_ads_get_campaigns',
    blurb: 'Every campaign in your Google Ads accounts, including MCC client accounts.',
    fields: ['Name, status & serving status', 'Channel type & bidding strategy', 'Budget amount'],
  },
};

function Toolkit({ names, platform }: { names: string[]; platform: string }) {
  const groups = TOOL_GROUPS.map((g) => ({ label: g.label, names: [] as string[] }));
  for (const n of names) groups[TOOL_GROUPS.findIndex((g) => g.test(n))]?.names.push(n);
  return (
    <div>
      <p>
        <b>
          {names.length} {platform} tools
        </b>
      </p>
      <p className="small muted tool-blurb">
        Everything your assistant can do in your {platform} accounts. <Link to="/docs#tools">Full list</Link>
      </p>
      <div className="kv">
        {groups
          .filter((g) => g.names.length)
          .map((g) => (
            <div key={g.label} title={g.names.join(', ')}>
              <Icon name="check" size={14} />
              <span>
                {g.label} <span className="faint">({g.names.length})</span>
              </span>
            </div>
          ))}
      </div>
    </div>
  );
}

function SingleTool({ doc }: { doc: (typeof TOOL_DOCS)['meta'] }) {
  return (
    <div>
      <p>
        <code>{doc.name}</code>
      </p>
      <p className="small muted tool-blurb">{doc.blurb}</p>
      <div className="kv">
        {doc.fields.map((f) => (
          <div key={f}>
            <Icon name="check" size={14} />
            <span>{f}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

export function ToolsCard({ meta, google, googleEnabled }: { meta: string[]; google: string[]; googleEnabled: boolean }) {
  const parts: ReactNode[] = [
    meta.length ? <Toolkit names={meta} platform="Meta" /> : <SingleTool doc={TOOL_DOCS.meta} />,
  ];
  if (googleEnabled)
    parts.push(google.length ? <Toolkit names={google} platform="Google Ads" /> : <SingleTool doc={TOOL_DOCS.google} />);
  return (
    <Card pad>
      <CardTitle className="mb-14">{parts.length > 1 || meta.length ? 'Your tools' : 'Your tool'}</CardTitle>
      <div className="tool-docs">
        {parts.map((p, i) => (
          <Fragment key={i}>
            {i > 0 && <hr className="rule" />}
            {p}
          </Fragment>
        ))}
      </div>
    </Card>
  );
}

export function PrivacyCard({ googleEnabled }: { googleEnabled: boolean }) {
  return (
    <Card pad>
      <CardTitle className="mb-14">Privacy &amp; security</CardTitle>
      <div className="kv">
        <div>
          <Icon name="shield" size={14} />
          <span>
            Create and edit tools change live ads and can spend budget. Your AI client asks you before running them;
            check each change before approving.
          </span>
        </div>
        <div>
          <Icon name="lock" size={14} />
          <span>Your {googleEnabled ? 'Meta and Google tokens are' : 'Meta token is'} encrypted at rest.</span>
        </div>
        <div>
          <Icon name="key" size={14} />
          <span>Rotate your private link or revoke an app anytime; access stops instantly.</span>
        </div>
      </div>
    </Card>
  );
}
