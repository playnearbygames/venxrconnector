import { useMeta } from '../../api/public.ts';
import { BrandIcon } from '../../components/BrandIcon.tsx';
import { ButtonLink } from '../../components/Button.tsx';
import { Badge } from '../../components/Badge.tsx';
import { Icon, type IconName } from '../../components/Icon.tsx';
import { useHead } from '../../lib/head.tsx';
import { availablePlatforms, platformCount, platformsLabel, toolTotal } from '../../lib/site.ts';
import type { Brand } from '../../theme/brandIcons.ts';
import { Demo } from './demo/Demo.tsx';
import { Faq, FAQ_GENERAL } from './Faq.tsx';
import { CompactPlanCards, ComparePlansLink } from './PlanCards.tsx';
import { Quickstart } from './Quickstart.tsx';
import { SupportedPlatforms } from './SupportedPlatforms.tsx';

const CLIENT_LOGOS: [Brand, string][] = [
  ['claude', 'Claude'],
  ['openai', 'ChatGPT'],
  ['claudecode', 'Claude Code'],
  ['cursor', 'Cursor'],
  ['gemini', 'Gemini CLI'],
  ['n8n', 'n8n'],
];

function Spark() {
  const points = 'M0 62 L25 60 L50 63 L75 59 L100 61 L125 58 L150 60 L175 55 L200 50 L225 44 L250 36 L275 30 L300 22 L320 18';
  return (
    <svg className="spark" viewBox="0 0 320 84" role="img" aria-label="Example: daily CPA rising from $18 to $41 over 14 days">
      <path className="base" d="M0 58H320" />
      <text x="4" y="54">
        target $20
      </text>
      <path className="area" d={`${points} L320 84 L0 84Z`} />
      <path className="line" d={points} />
      <circle className="dot" cx="320" cy="18" r="4" />
      <text x="252" y="12">
        CPA $41
      </text>
    </svg>
  );
}

function Bento() {
  return (
    <div className="bento">
      <div className="tile span-3">
        <span className="kicker">Build</span>
        <h3>Turns a brief into campaigns</h3>
        <p>
          Describe the offer, budget and audience. Your AI creates the campaign, ad sets and ads, paused, and waits for
          your go-ahead.
        </p>
        <div className="art mini-chat">
          <div className="u">Launch a $60/day conversions campaign for the winter sale. Keep it paused.</div>
          <div className="t">meta_create_campaign · meta_create_adset · meta_create_ad</div>
          <div className="a">
            <b>Campaign built</b>: 1 campaign, 3 ad sets, 6 ads. Status <b>PAUSED</b>. Ready for review.
          </div>
        </div>
      </div>
      <div className="tile span-3">
        <span className="kicker">Where you work</span>
        <h3>Lives inside your AI assistant</h3>
        <p>No new dashboard to learn. Ask in Claude, ChatGPT or your editor, with the same account access everywhere.</p>
        <div className="art">
          <div className="chips">
            {CLIENT_LOGOS.map(([b, label]) => (
              <span key={b}>
                <BrandIcon name={b} size={14} />
                {label}
              </span>
            ))}
            <span>Any MCP client</span>
          </div>
        </div>
      </div>
      <div className="tile span-2">
        <span className="kicker">Monitor</span>
        <h3>Catches problems early</h3>
        <p>Pacing, rising CPA, ad fatigue and broken tracking, spotted across every account you manage.</p>
        <div className="art">
          <Spark />
        </div>
      </div>
      <div className="tile span-2">
        <span className="kicker">Trace</span>
        <h3>Every call on the record</h3>
        <p>Each tool call is logged with its account, arguments, result and the exact API requests it made.</p>
        <div className="art log">
          <div>
            <span className="faint">09:14</span>
            <span className="tn">meta_get_insights</span>
            <Badge tone="ok">ok</Badge>
          </div>
          <div>
            <span className="faint">09:16</span>
            <span className="tn">meta_update_adset</span>
            <Badge tone="ok">ok</Badge>
          </div>
          <div>
            <span className="faint">09:21</span>
            <span className="tn">google_ads_get_campaigns</span>
            <Badge tone="blocked">blocked</Badge>
          </div>
        </div>
      </div>
      <div className="tile span-2">
        <span className="kicker">Control</span>
        <h3>You approve what goes live</h3>
        <p>Write tools are flagged, new campaigns start paused, and the AI only touches accounts you enable.</p>
        <div className="art">
          <div className="approve fs-125">
            <span>
              Raise budget to <b>$120/day</b>?
            </span>
            <span className="btns">
              <span className="btn btn-sm">Approve</span>
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}

function TraceExample() {
  const rows: [string, string, 'ok' | 'blocked', string][] = [
    ['09:14', 'meta_get_account_insights', 'ok', '1184'],
    ['09:14', 'google_ads_get_search_terms_report', 'ok', '903'],
    ['09:16', 'meta_update_adset', 'ok', '640'],
    ['09:21', 'google_ads_pause_campaign', 'blocked', '4'],
  ];
  return (
    <div className="card trace" aria-label="Example call log">
      <div className="row h">
        <span>Time</span>
        <span>Tool</span>
        <span>Status</span>
        <span className="ta-right">ms</span>
      </div>
      {rows.map(([time, tool, tone, ms]) => (
        <div className="row" key={tool}>
          <span className="num ta-left">{time}</span>
          <span className="tool">{tool}</span>
          <span>
            <Badge tone={tone}>{tone === 'ok' ? 'success' : 'blocked'}</Badge>
          </span>
          <span className="num">{ms}</span>
        </div>
      ))}
      <div className="detail">
        <b>POST</b> /v26.0/23851…/ status=PAUSED
        <br />
        <b>GET</b> /v26.0/act_1043…/insights fields=spend,actions access_token=***redacted***
      </div>
    </div>
  );
}

const GUARANTEES: [IconName, string, string][] = [
  ['shield', 'Changes need your OK', 'Create, update, pause and remove tools are marked as changes, so your assistant asks first.'],
  ['key', 'You choose the accounts', 'The AI works only in the accounts you enable, on every platform. Anything else is blocked and logged.'],
  ['lock', 'Credentials stay here', 'Platform tokens are encrypted with AES-256-GCM and never reach the AI client or model.'],
  ['refresh', 'Revoke in one click', 'Disconnect a platform, rotate your link or remove an app’s access instantly.'],
];

const TRACE_CHECKS = [
  'Which assistant called, through OAuth or your private link',
  'Account, tool, duration and outcome for every request',
  'Upstream API calls with access tokens redacted',
  'Blocked calls when a plan limit or disabled account stops them',
];

export default function HomePage() {
  const meta = useMeta();
  const { brand, googleEnabled: google, mcpUrl } = meta;
  const total = toolTotal(meta);
  const platforms = platformsLabel(meta);
  const count = platformCount(meta);
  const available = availablePlatforms(meta);
  const others = available.length;
  // The demo also reads from one more ad platform people can connect now (LinkedIn when it's there).
  const ads = available.filter((p) => p.kind === 'ads');
  const demoPlatform = ads.find((p) => p.key === 'linkedin_ads') ?? ads[0];
  useHead(
    `${brand}: run ${platforms} from Claude and ChatGPT`,
    `Connect ${platforms} to Claude, ChatGPT, Cursor and any MCP client. ${total} tools to analyse, build and optimise campaigns, with every call logged.`,
  );

  return (
    <>
      <section className="hero">
        <div className="container">
          <span className="pill">
            <span className="new">New</span> One-click connect for Claude and ChatGPT
          </span>
          <h1>
            Run your ad accounts from <span className="warm">the AI you already use.</span>
          </h1>
          <p className="lead">
            {brand} is the MCP server for {platforms}. Ask questions, get answers from live data, and launch or fix
            campaigns from Claude, ChatGPT or Cursor. You approve every change.
          </p>
          <div className="cta">
            <ButtonLink size="lg" to="/signup">
              Start free <Icon name="arrow" />
            </ButtonLink>
            <ButtonLink variant="ghost" size="lg" to="/#quickstart">
              Connect in 2 minutes
            </ButtonLink>
          </div>
          <div className="trust">
            <span>
              <Icon name="check" size={14} /> Free plan, no card
            </span>
            <span>
              <Icon name="check" size={14} /> {count} platforms
            </span>
            <span>
              <Icon name="check" size={14} /> {total} tools
            </span>
            <span>
              <Icon name="check" size={14} /> Every call logged
            </span>
          </div>
          <Demo brand={brand} mcpUrl={mcpUrl} total={total} google={google} extra={demoPlatform} />
        </div>
      </section>

      <section className="section tight">
        <div className="container">
          <p className="small faint center mb-18">
            Works with the AI tools your team already uses, on the ad platforms you already pay for
          </p>
          <div className="strip">
            {CLIENT_LOGOS.map(([b, label]) => (
              <span className="item" key={b}>
                <BrandIcon name={b} size={20} />
                {label}
              </span>
            ))}
            <span className="faint">·</span>
            <span className="strip-group">
              <span className="item">
                <BrandIcon name="meta" size={20} />
                Meta Ads
              </span>
              {google && (
                <span className="item">
                  <BrandIcon name="googleads" size={20} />
                  Google Ads
                </span>
              )}
              {others > 0 && (
                <a className="item" href="#platforms">
                  + {others} more
                </a>
              )}
            </span>
          </div>
        </div>
      </section>

      <section className="section" id="product">
        <div className="container">
          <div className="section-head">
            <span className="pill">What {brand} does</span>
            <h2>A media buyer’s toolkit, inside a chat</h2>
            <p>
              {total} tools across {platforms}: reporting, audits, targeting, creatives, budgets and bulk edits.
            </p>
          </div>
          <Bento />
        </div>
      </section>

      <SupportedPlatforms meta={meta} />

      <section className="section alt" id="quickstart">
        <div className="container">
          <div className="section-head">
            <span className="pill">Your AI workspace</span>
            <h2>Connected in three steps</h2>
            <p>Pick your assistant. No code, no developer tokens, nothing to host.</p>
          </div>
          <Quickstart brand={brand} server={mcpUrl} />
        </div>
      </section>

      <section className="section" id="how">
        <div className="container">
          <div className="section-head">
            <span className="pill">How it works</span>
            <h2>Delegate the busywork, keep the decisions</h2>
          </div>
          <div className="process">
            <div>
              <span className="k">Step 1 · Connect</span>
              <h3>Link your platforms</h3>
              <p>
                Sign in to Meta{google ? ', Google Ads' : ''}
                {others > 0 ? ` or any of ${others} more platforms` : ''}, then choose the accounts the AI may use.
                Business Manager and MCC client accounts work too.
              </p>
            </div>
            <div>
              <span className="k">Step 2 · Ask</span>
              <h3>Brief it like a teammate</h3>
              <p>“Why did CPA jump on Tuesday?” “Build a retargeting campaign.” Reads run instantly against live data.</p>
            </div>
            <div>
              <span className="k">Step 3 · Approve</span>
              <h3>Review, then ship</h3>
              <p>Changes are flagged, so your AI asks before running them. Everything it did is in your call log.</p>
            </div>
          </div>
        </div>
      </section>

      <section className="section alt">
        <div className="container split">
          <div>
            <span className="pill">Call tracing</span>
            <h2>See exactly what your AI did, call by call</h2>
            <p className="muted lead-16">
              Every tool call is recorded with the client that made it, the account, the arguments, the response, and
              each platform API request underneath. Filter by platform, tool or status and open any call
              for the full trace.
            </p>
            <div className="checks">
              {TRACE_CHECKS.map((c) => (
                <div key={c}>
                  <Icon name="check" size={15} />
                  <span>{c}</span>
                </div>
              ))}
            </div>
          </div>
          <TraceExample />
        </div>
      </section>

      <section className="section">
        <div className="container">
          <div className="section-head">
            <span className="pill">Built for real budgets</span>
            <h2>Safe by default</h2>
          </div>
          <div className="guarantees">
            {GUARANTEES.map(([icon, title, text]) => (
              <div key={title}>
                <span className="icon-tile">
                  <Icon name={icon} size={17} />
                </span>
                <h3>{title}</h3>
                <p>{text}</p>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="section alt">
        <div className="container">
          <div className="section-head">
            <span className="pill">Pricing</span>
            <h2>Start free. Upgrade when it pays for itself.</h2>
            <p>
              Every plan includes every tool on all {count} platforms. Pay for tool calls and accounts, never a share of
              ad spend.
            </p>
          </div>
          <CompactPlanCards />
          <ComparePlansLink />
        </div>
      </section>

      <section className="section">
        <div className="container">
          <div className="section-head">
            <h2>Questions</h2>
          </div>
          <Faq items={FAQ_GENERAL} />
        </div>
      </section>

      <section className="section tight pt-0">
        <div className="container">
          <div className="band">
            <h2>Give your AI the keys. Keep the final say.</h2>
            <p>Free plan, no credit card. Connect {platforms} in two minutes.</p>
            <div className="cta mt-0">
              <ButtonLink size="lg" variant="light" to="/signup">
                Create your account <Icon name="arrow" />
              </ButtonLink>
              <ButtonLink size="lg" variant="ghost" to="/docs">
                Read the docs
              </ButtonLink>
            </div>
          </div>
        </div>
      </section>
    </>
  );
}
