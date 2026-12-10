import type { ReactNode, Ref } from 'react';
import { BrandIcon, Logo } from '../../../components/BrandIcon.tsx';
import { Icon } from '../../../components/Icon.tsx';
import type { DemoView } from './view.ts';
import type { CallGroup } from './useDemoPlayer.ts';

/**
 * The real setup and use of venxr inside each AI client, recreated in HTML:
 *   Claude  → Settings › Connectors › Add custom connector, then a chat with tool use and Claude's permission prompt
 *   ChatGPT → Settings › Apps & Connectors › New connector, then a chat with "Called tool" rows and a Confirm card
 *   Cursor  → Cursor Settings › MCP (mcp.json), then the Agent panel with "Run tool"
 * Every client signs in through venxr's own consent screen (the real /oauth/consent page design).
 */

export interface SkinProps {
  v: DemoView;
  brand: string;
  /** "<brand> Ads", the connector name. */
  name: string;
  url: string;
  host: string;
  total: number;
  google: boolean;
  extra?: DemoPlatform;
  question: string;
  threadRef: Ref<HTMLDivElement>;
}

export const CLIENT_ADDR = {
  claude: { connect: 'claude.ai/settings/connectors', chat: 'claude.ai/chat/q3-waste-review' },
  chatgpt: { connect: 'chatgpt.com/#settings/Connectors', chat: 'chatgpt.com/c/ad-spend-review' },
  cursor: { connect: 'Cursor Settings — MCP', chat: 'ads-report.ts — Agent' },
} as const;

export type ClientId = keyof typeof CLIENT_ADDR;

/** A connector the demo also reads from: its key (tool prefix) and name. */
export interface DemoPlatform {
  key: string;
  name: string;
}

/** The read tools, as Claude titles them or by MCP name. */
const reads = (google: boolean, extra: DemoPlatform | undefined, titled: boolean) =>
  titled
    ? ['Get account insights', ...(google ? ['Get search terms report'] : []), ...(extra ? ['Run report'] : [])]
    : [
        'meta_get_account_insights',
        ...(google ? ['google_ads_get_search_terms_report'] : []),
        ...(extra ? [`${extra.key}_run_report`] : []),
      ];

function WasteTable({ google, extra }: { google: boolean; extra?: DemoPlatform }) {
  return (
    <table className="waste">
      <tbody>
        <tr>
          <td>
            <span className="tagp">Meta</span>Prospecting · Broad 25–54
          </td>
          <td>$1,240 · 0 purchases</td>
        </tr>
        <tr>
          <td>
            <span className="tagp">{google ? 'Google' : 'Meta'}</span>
            {google ? 'Search terms containing “free”' : 'Interest stack · Fitness'}
          </td>
          <td>{google ? '$410 · 0 conv.' : '$380 · 0 purchases'}</td>
        </tr>
        <tr>
          <td>
            <span className="tagp">Meta</span>Retargeting · 30 days
          </td>
          <td>frequency 7.8</td>
        </tr>
        {extra && (
          <tr>
            <td>
              <span className="tagp">{extra.name.replace(/ Ads$/, '')}</span>Lead gen · Broad job titles
            </td>
            <td>$290 · 0 leads</td>
          </tr>
        )}
      </tbody>
    </table>
  );
}

/** venxr's consent screen, opened by every client in a browser popup. */
function ConsentPopup({ v, client, brand, host }: { v: DemoView; client: string; brand: string; host: string }) {
  return (
    <div className="modal-wrap" {...v.step('consent')}>
      <div className="popup">
        <div className="popup-bar">
          <span className="dots">
            <i />
            <i />
            <i />
          </span>
          <span className="addr">
            <Icon name="lock" size={11} /> {host}/oauth/consent
          </span>
        </div>
        <div className="popup-body">
          <Logo />
          <h4>Connect {client}?</h4>
          <p>
            <b>{client}</b> wants to use your {brand} account.
          </p>
          <ul>
            <li>Read campaigns and performance in the ad accounts you enabled</li>
            <li>Create, edit and pause ads when you approve it in the app</li>
          </ul>
          <div className="popup-btns">
            <span className={v.press('allow', 'pbtn primary')}>Allow access</span>
            <span className="pbtn">Cancel</span>
          </div>
        </div>
      </div>
    </div>
  );
}

const Check = () => (
  <span className="st">
    <Icon name="check" size={12} />
  </span>
);

/** One group of tool-call rows; `items` are the per-call contents. */
function Calls({ v, group, cls, rowCls, items }: { v: DemoView; group: CallGroup; cls: string; rowCls: string; items: ReactNode[] }) {
  return (
    <div className={cls} {...v.step(group)}>
      {items.map((item, i) => (
        <div key={i} className={v.call(group, i, rowCls)} data-call="">
          <Check />
          {item}
        </div>
      ))}
    </div>
  );
}

function Side({ title, items, on }: { title: string; items: string[]; on: string }) {
  return (
    <aside className="app-side">
      <b>{title}</b>
      {items.map((s) => (
        <span key={s} className={s === on ? 'on' : undefined}>
          {s}
        </span>
      ))}
    </aside>
  );
}

export function ClaudeSkin({ v, brand, name, url, host, total, google, extra, question, threadRef }: SkinProps) {
  const tool = (label: string) => (
    <>
      <span>{label}</span>
      <span className="src">{name}</span>
      <span className="chev">›</span>
    </>
  );
  return (
    <>
      <div className="scene" {...v.scene('connect')}>
        <div className="cl-settings">
          <Side title="Settings" items={['General', 'Account', 'Privacy', 'Billing', 'Capabilities', 'Connectors']} on="Connectors" />
          <main className="cl-main">
            <h3>Connectors</h3>
            <p className="sub">Allow Claude to reference other apps and services for more context.</p>
            <div className="cl-conn" {...v.step('connected')}>
              <span className="cl-ico">
                <Logo />
              </span>
              <div>
                <b>{name}</b>
                <small>Custom · {total} tools</small>
              </div>
              <span className="cl-badge">Connected</span>
              <span className="cl-cfg">Configure</span>
            </div>
            <span className="cl-addbtn">+ Add custom connector</span>
          </main>
        </div>
        <div className="modal-wrap" {...v.step('add')}>
          <div className="cl-modal">
            <h4>
              Add custom connector <span className="beta">BETA</span>
            </h4>
            <p className="sub">Connect Claude to your data and tools.</p>
            <div className="fld">
              <div className={v.typing('name', 'box')} data-name="">
                {v.text('name', name)}
              </div>
            </div>
            <div className="fld">
              <div className={v.typing('url', 'box')} data-url="">
                {v.text('url', url)}
              </div>
            </div>
            <span className="adv">Advanced settings ›</span>
            <p className="warn-line">Only use connectors from developers you trust.</p>
            <div className="mbtns">
              <span className="mbtn">Cancel</span>
              <span className={v.press('add', 'mbtn dark')}>Add</span>
            </div>
          </div>
        </div>
        <ConsentPopup v={v} client="Claude" brand={brand} host={host} />
      </div>
      <div className="scene" {...v.scene('chat')}>
        <div className="cl-chat">
          <div className="cl-thread" ref={threadRef}>
            <div className={v.typing('ask', 'cl-user')} {...v.step('ask')}>
              {v.text('ask', question)}
            </div>
            <Calls
              v={v}
              group="calls1"
              cls="cl-tools"
              rowCls="cl-tool"
              items={reads(google, extra, true).map(tool)}
            />
            <div className="cl-answer" {...v.step('answer')}>
              <p>Three items spent money last week without results:</p>
              <WasteTable google={google} extra={extra} />
            </div>
            <div className="cl-perm" {...v.step('approve')}>
              <div className="cl-perm-h">
                <BrandIcon name="claude" size={14} /> Claude wants to use <b>Update ad set</b> from <b>{name}</b>
              </div>
              <div className="cl-perm-args mono">adset_id: 23851… · status: PAUSED</div>
              <div className="cl-perm-btns">
                <span className="mbtn">Deny</span>
                <span className="mbtn">Always allow</span>
                <span className={v.press('approve', 'mbtn dark')}>Allow once</span>
              </div>
            </div>
            <Calls
              v={v}
              group="calls2"
              cls="cl-tools"
              rowCls="cl-tool"
              items={[tool('Update ad set'), ...(google ? [tool('Add negative keyword')] : [])]}
            />
            <div className="cl-answer" {...v.step('done')}>
              <p>
                Done. I paused <b>Prospecting · Broad</b>
                {google && (
                  <>
                    {' '}
                    and added <b>6 negative keywords</b>
                  </>
                )}
                . Both changes are in your {brand} call log.
              </p>
            </div>
          </div>
          <div className="cl-input">
            <span className="ph">Reply to Claude…</span>
            <div className="row">
              <span className="ib">+</span>
              <span className="ib">
                <Icon name="search" size={13} />
              </span>
              <span className="model">Opus 4.5 ⌄</span>
              <span className="send">↑</span>
            </div>
          </div>
        </div>
      </div>
    </>
  );
}

export function ChatGptSkin({ v, brand, name, url, host, total, google, extra, question, threadRef }: SkinProps) {
  const tool = (toolName: string) => (
    <>
      Called tool <b>{name}</b>
      <span className="mono">{toolName}</span>
    </>
  );
  return (
    <>
      <div className="scene" {...v.scene('connect')}>
        <div className="gp-settings">
          <Side
            title="Settings"
            items={['General', 'Notifications', 'Personalization', 'Apps & Connectors', 'Data controls', 'Security']}
            on="Apps & Connectors"
          />
          <main className="gp-main">
            <h3>Apps &amp; Connectors</h3>
            <div className="gp-conn" {...v.step('connected')}>
              <span className="cl-ico">
                <Logo />
              </span>
              <div>
                <b>{name}</b>
                <small>DEV · {total} tools</small>
              </div>
              <span className="gp-badge">Connected</span>
            </div>
            <div className="gp-form" {...v.step('add')}>
              <b className="gp-title">
                New Connector <span className="beta">BETA</span>
              </b>
              <div className="fld">
                <small>Name</small>
                <div className={v.typing('name', 'box')} data-name="">
                  {v.text('name', name)}
                </div>
              </div>
              <div className="fld">
                <small>MCP Server URL</small>
                <div className={v.typing('url', 'box')} data-url="">
                  {v.text('url', url)}
                </div>
              </div>
              <div className="fld">
                <small>Authentication</small>
                <div className="box sel">
                  OAuth <span>⌄</span>
                </div>
              </div>
              <label className="gp-check">
                <span className="cb">
                  <Icon name="check" size={11} />
                </span>{' '}
                I trust this application
              </label>
              <div className="mbtns">
                <span className={v.press('add', 'mbtn black')}>Create</span>
              </div>
            </div>
          </main>
        </div>
        <ConsentPopup v={v} client="ChatGPT" brand={brand} host={host} />
      </div>
      <div className="scene" {...v.scene('chat')}>
        <div className="gp-chat">
          <div className="gp-thread" ref={threadRef}>
            <div className={v.typing('ask', 'gp-user')} {...v.step('ask')}>
              {v.text('ask', question)}
            </div>
            <Calls
              v={v}
              group="calls1"
              cls="gp-tools"
              rowCls="gp-tool"
              items={reads(google, extra, false).map(tool)}
            />
            <div className="gp-answer" {...v.step('answer')}>
              <p>Three items spent money last week without results:</p>
              <WasteTable google={google} extra={extra} />
            </div>
            <div className="gp-confirm" {...v.step('approve')}>
              <div>
                <b>{name}</b> wants to run <span className="mono">meta_update_adset</span>
              </div>
              <pre className="mono">{'{ "adset_id": "23851…", "status": "PAUSED" }'}</pre>
              <div className="mbtns">
                <span className="mbtn">Deny</span>
                <span className={v.press('approve', 'mbtn black')}>Confirm</span>
              </div>
            </div>
            <Calls
              v={v}
              group="calls2"
              cls="gp-tools"
              rowCls="gp-tool"
              items={[tool('meta_update_adset'), ...(google ? [tool('google_ads_add_negative_keyword')] : [])]}
            />
            <div className="gp-answer" {...v.step('done')}>
              <p>Done. Both changes are live and logged in {brand}.</p>
            </div>
          </div>
          <div className="gp-input">
            <span className="ib">+</span>
            <span className="ph">Ask anything</span>
            <span className="ib">
              <Icon name="chat" size={13} />
            </span>
            <span className="send">↑</span>
          </div>
        </div>
      </div>
    </>
  );
}

export function CursorSkin({ v, brand, url, host, total, google, extra, question, threadRef }: SkinProps) {
  const tool = (toolName: string) => (
    <>
      Called MCP tool <span className="mono">{toolName}</span>
    </>
  );
  return (
    <>
      <div className="scene" {...v.scene('connect')}>
        <div className="cu-settings">
          <Side
            title="Cursor Settings"
            items={['General', 'Models', 'Rules & Memories', 'Tools & MCP', 'Indexing']}
            on="Tools & MCP"
          />
          <main className="cu-main">
            <h3>MCP Tools</h3>
            <div className="cu-conn" {...v.step('connected')}>
              <span className="dot" />
              <b>venxr-ads</b>
              <small>{total} tools enabled</small>
              <span className="tog on" />
            </div>
            <div className="cu-file" {...v.step('add')}>
              <div className="cu-tab">~/.cursor/mcp.json</div>
              <pre className="cu-code">
                {'{\n  "mcpServers": {\n    "'}
                <span className={v.typing('name')} data-name="">
                  {v.text('name', 'venxr-ads')}
                </span>
                {'": {\n      "url": "'}
                <span className={v.typing('url')} data-url="">
                  {v.text('url', url)}
                </span>
                {'"\n    }\n  }\n}'}
              </pre>
              <div className="mbtns">
                <span className={v.press('add', 'mbtn blue')}>Save</span>
              </div>
            </div>
          </main>
        </div>
        <ConsentPopup v={v} client="Cursor" brand={brand} host={host} />
      </div>
      <div className="scene" {...v.scene('chat')}>
        <div className="cu-chat">
          <div className="cu-thread" ref={threadRef}>
            <div className={v.typing('ask', 'cu-user')} {...v.step('ask')}>
              {v.text('ask', question)}
            </div>
            <Calls
              v={v}
              group="calls1"
              cls="cu-tools"
              rowCls="cu-tool"
              items={reads(google, extra, false).map(tool)}
            />
            <div className="cu-answer" {...v.step('answer')}>
              <p>Three items spent money last week without results:</p>
              <WasteTable google={google} extra={extra} />
            </div>
            <div className="cu-run" {...v.step('approve')}>
              <span>
                Run MCP tool <span className="mono">meta_update_adset</span>?
              </span>
              <span className="mbtns">
                <span className="mbtn">Skip</span>
                <span className={v.press('approve', 'mbtn blue')}>Run ⏎</span>
              </span>
            </div>
            <Calls
              v={v}
              group="calls2"
              cls="cu-tools"
              rowCls="cu-tool"
              items={[tool('meta_update_adset'), ...(google ? [tool('google_ads_add_negative_keyword')] : [])]}
            />
            <div className="cu-answer" {...v.step('done')}>
              <p>Done. Paused the ad set{google ? ' and added the negatives' : ''}.</p>
            </div>
          </div>
          <div className="cu-input">
            <span className="ph">Plan, search, build anything</span>
            <div className="row">
              <span className="chip">∞ Agent ⌄</span>
              <span className="chip">claude-4.5-sonnet ⌄</span>
              <span className="send">↑</span>
            </div>
          </div>
        </div>
      </div>
    </>
  );
}
