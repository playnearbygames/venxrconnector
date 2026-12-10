import { Fragment } from 'react';
import { Link } from 'react-router';
import { useMeta, useTools } from '../../api/public.ts';
import { useHead } from '../../lib/head.tsx';
import { serverKey } from '../../lib/site.ts';

const SECTIONS: [id: string, title: string][] = [
  ['quick-start', 'Quick start'],
  ['claude', 'Claude'],
  ['chatgpt', 'ChatGPT'],
  ['claude-code', 'Claude Code'],
  ['cursor', 'Cursor and VS Code'],
  ['gemini', 'Gemini CLI'],
  ['api', 'n8n and API'],
  ['tools', 'Tool list'],
  ['limits', 'Limits and errors'],
  ['tracing', 'Call log and tracing'],
];

function ToolGrid({ names }: { names: string[] }) {
  if (!names.length) return <p>The tool list loads when the tools service is running.</p>;
  return (
    <div className="tool-grid">
      {names.map((n) => (
        <code key={n}>{n}</code>
      ))}
    </div>
  );
}

export default function DocsPage() {
  const meta = useMeta();
  const { brand, mcpUrl: url, googleEnabled: google, toolCounts } = meta;
  const tools = useTools();
  const key = serverKey(brand);
  useHead(`Setup guides · ${brand}`);
  return (
    <div className="container doc">
      <nav className="doc-nav">
        <span className="h">On this page</span>
        {SECTIONS.map(([id, t]) => (
          <a key={id} href={`#${id}`}>
            {t}
          </a>
        ))}
      </nav>
      <article className="prose">
        <h1>Setup guides</h1>
        <p>{brand} is a hosted MCP server. Your AI client talks to it at one URL:</p>
        <pre>{url}</pre>

        <h2 id="quick-start">Quick start</h2>
        <ol>
          <li>
            <Link to="/signup">Create an account</Link> and connect Meta Ads{google ? ', Google Ads' : ''} or any other
            platform on the <Link to="/dashboard/platforms">Platforms</Link> page.
          </li>
          <li>
            On <Link to="/dashboard/accounts">Accounts</Link>, choose which accounts the AI may use.
          </li>
          <li>
            Add the URL above to your AI client using one of the guides below, then ask a question like{' '}
            <i>&quot;List my active campaigns&quot;</i>.
          </li>
        </ol>
        <p>
          There are two ways to authenticate. <b>OAuth</b> (Claude, ChatGPT and most desktop clients): add the URL and
          click Connect; you&apos;ll log in to {brand} and approve access. <b>Private link</b> (Cursor, n8n, scripts):
          copy the link with your secret from the dashboard, or send it as <code>Authorization: Bearer vxr_…</code>.
        </p>

        <h2 id="claude">Claude (claude.ai and Claude Desktop)</h2>
        <ol>
          <li>
            Open <b>Settings → Connectors</b> and click <b>Add custom connector</b>.
          </li>
          <li>
            Name it <i>{brand} Ads</i> and paste <code>{url}</code>.
          </li>
          <li>
            Click <b>Connect</b>, log in to {brand} and approve. In a chat, enable the connector from the tools menu.
          </li>
        </ol>

        <h2 id="chatgpt">ChatGPT</h2>
        <ol>
          <li>
            Go to <b>Settings → Apps &amp; Connectors → Advanced settings</b> and turn on <b>Developer mode</b>.
          </li>
          <li>
            Click <b>Create</b>, name it, and paste <code>{url}</code> as the MCP server URL.
          </li>
          <li>
            Choose <b>OAuth</b> as the authentication, save, and approve access when asked.
          </li>
        </ol>

        <h2 id="claude-code">Claude Code</h2>
        <pre>{`claude mcp add --transport http ${key} ${url}`}</pre>
        <p>
          Then run <code>/mcp</code> in Claude Code and choose <b>Authenticate</b>.
        </p>

        <h2 id="cursor">Cursor and VS Code</h2>
        <p>
          Add to <code>.cursor/mcp.json</code> (or your editor&apos;s MCP settings). Clients that support OAuth will prompt
          you to log in; otherwise use your private link from the dashboard as the URL.
        </p>
        <pre>{`{
  "mcpServers": {
    "${key}": { "url": "${url}" }
  }
}`}</pre>

        <h2 id="gemini">Gemini CLI</h2>
        <p>
          Add to <code>~/.gemini/settings.json</code>, using your private link from the dashboard:
        </p>
        <pre>{`{ "mcpServers": { "${key}": { "httpUrl": "${url}/vxr_YOUR_SECRET" } } }`}</pre>

        <h2 id="api">n8n, scripts and other API clients</h2>
        <p>
          Send JSON-RPC <code>POST</code> requests to <code>{url}</code> with the header{' '}
          <code>Authorization: Bearer vxr_YOUR_SECRET</code>. The server is stateless Streamable HTTP, so no session
          handshake is required.
        </p>
        <pre>{`curl ${url} -H "Authorization: Bearer vxr_YOUR_SECRET" \\
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \\
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'`}</pre>

        <h2 id="tools">Tool list</h2>
        <p>
          Tools whose names contain <i>create, update, pause, enable, remove, add, set, upload</i> change your accounts
          and are marked so your AI asks before running them.
        </p>
        <h3>Meta Ads ({tools.meta.length || toolCounts.meta})</h3>
        <ToolGrid names={tools.meta} />
        {google && (
          <>
            <h3>Google Ads ({tools.google.length || toolCounts.google})</h3>
            <ToolGrid names={tools.google} />
          </>
        )}
        {(meta.platforms ?? []).map((p) => {
          const names = tools.others?.[p.key] ?? [];
          return (
            <Fragment key={p.key}>
              <h3>
                {p.name} ({names.length || p.tools}){!p.available && ' · coming soon'}
              </h3>
              <ToolGrid names={names} />
            </Fragment>
          );
        })}

        <h2 id="limits">Limits and errors</h2>
        <ul>
          <li>
            <b>Monthly calls:</b> each tool run is one call. When you reach your plan&apos;s limit, the AI receives a
            message saying so and nothing runs until the 1st of next month (UTC) or until you upgrade.
          </li>
          <li>
            <b>Accounts:</b> calls that name an account you haven&apos;t enabled are blocked, on every platform. Enable
            accounts on each platform&apos;s page, up to your plan&apos;s limit.
          </li>
          <li>
            <b>Expired connections:</b> some platforms end access after a while (Meta after about 60 days). When that
            happens, the AI is told to ask you to reconnect, and the dashboard shows a reconnect button. Such calls are
            not counted.
          </li>
          <li>
            <b>Platform rate limits:</b> every platform throttles heavy usage. Tools retry automatically with backoff.
          </li>
        </ul>

        <h2 id="tracing">Call log and tracing</h2>
        <p>
          The <Link to="/dashboard/activity">Activity</Link> page lists every call: time, AI client, tool, account,
          status and duration. Open a call to see its arguments, the response it returned, and every underlying platform
          API request it made, with access tokens redacted. How long calls are kept depends on
          your plan.
        </p>
      </article>
    </div>
  );
}
