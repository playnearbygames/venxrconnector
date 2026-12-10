import { useState } from 'react';
import { Link } from 'react-router';
import { useRegenerateLink } from '../../api/dashboard.ts';
import { errorMessage } from '../../api/client.ts';
import { Button } from '../../components/Button.tsx';
import { CardBody, CardHead } from '../../components/Card.tsx';
import { CopyButton } from '../../components/CopyButton.tsx';
import { Icon } from '../../components/Icon.tsx';
import { Tabs } from '../../components/Tabs.tsx';
import { useNotify } from '../../lib/notify.ts';
import { serverKey } from '../../lib/site.ts';

const selectAll = (e: { currentTarget: HTMLInputElement }) => e.currentTarget.select();

function clientTabs(server: string, privateLink: string, brand: string) {
  const key = serverKey(brand);
  return [
    {
      id: 'claude',
      label: 'Claude',
      content: (
        <>
          <ol>
            <li>
              Open <b>claude.ai</b> (or Claude Desktop) → <b>Settings → Connectors</b> → <b>Add custom connector</b>.
            </li>
            <li>
              Paste the <b>server URL</b> <code>{server}</code> and click <b>Connect</b>.
            </li>
            <li>Log in and approve. In a chat, enable the connector from the tools menu.</li>
          </ol>
          <p className="small muted mt-12">
            Claude Code (then run <code>/mcp</code> → Authenticate):
          </p>
          <pre>{`claude mcp add --transport http ${key} ${server}`}</pre>
        </>
      ),
    },
    {
      id: 'chatgpt',
      label: 'ChatGPT',
      content: (
        <ol>
          <li>
            Go to <b>Settings → Apps &amp; Connectors → Advanced</b> and turn on <b>Developer mode</b>.
          </li>
          <li>
            Click <b>Create</b> and paste the server URL <code>{server}</code>.
          </li>
          <li>
            Choose <b>OAuth</b> authentication, save, approve access, then pick it in a new chat.
          </li>
        </ol>
      ),
    },
    {
      id: 'cursor',
      label: 'Cursor',
      content: (
        <>
          <p>
            Add to <code>.cursor/mcp.json</code>. This uses your private link, so no login is needed:
          </p>
          <pre className="secret">{`{
  "mcpServers": {
    "${key}": { "url": "${privateLink}" }
  }
}`}</pre>
        </>
      ),
    },
    {
      id: 'gemini',
      label: 'Gemini CLI',
      content: (
        <>
          <p>
            Add this to <code>~/.gemini/settings.json</code>:
          </p>
          <pre className="secret">{`{
  "mcpServers": {
    "${key}": { "httpUrl": "${privateLink}" }
  }
}`}</pre>
        </>
      ),
    },
    {
      id: 'api',
      label: 'n8n / API',
      content: (
        <p>
          Send JSON-RPC <code>POST {server}</code> with the header{' '}
          <code>Authorization: Bearer &lt;your link&apos;s secret, starting vxr_&gt;</code>. See the{' '}
          <Link to="/docs#api">API guide</Link>.
        </p>
      ),
    },
  ];
}

/** Server URL (OAuth clients), the private link (secret, blurred until shown) and per-client instructions. */
export function LinkCard({
  serverUrl,
  privateLink,
  connected,
  brand,
}: {
  serverUrl: string;
  privateLink: string;
  connected: boolean;
  brand: string;
}) {
  const [revealed, setRevealed] = useState(false);
  const regenerate = useRegenerateLink();
  const notify = useNotify();
  const onRegenerate = () => {
    if (
      !window.confirm(
        'Create a new private link? The current link will stop working everywhere you pasted it. OAuth-connected apps are not affected.',
      )
    )
      return;
    regenerate.mutate(undefined, {
      onSuccess: () => notify.ok('New private link created. Update it wherever you pasted the old one.'),
      onError: (e) => notify.err(errorMessage(e)),
    });
  };

  return (
    <div className={revealed ? 'card show-secrets' : 'card'}>
      <CardHead
        title="Connect your AI"
        icon="link"
        right={
          <Button variant="ghost" size="sm" title="Rotate private link" disabled={regenerate.isPending} onClick={onRegenerate}>
            <Icon name="refresh" size={14} /> New private link
          </Button>
        }
      />
      <CardBody>
        <label htmlFor="mcp-server" className="mt-0">
          Server URL <span className="faint fw-500">for Claude, ChatGPT and other OAuth clients</span>
        </label>
        <div className="copy-field">
          <input id="mcp-server" type="text" readOnly value={serverUrl} aria-label="MCP server URL" onFocus={selectAll} />
          <CopyButton size="sm" text={serverUrl} />
        </div>
        <label htmlFor="mcp-url">
          Private link <span className="faint fw-500">for Cursor, Gemini CLI, n8n and scripts. Keep it secret.</span>
        </label>
        <div className="copy-field">
          <input
            className="secret"
            id="mcp-url"
            type="text"
            readOnly
            value={privateLink}
            aria-label="Your private MCP link"
            onFocus={selectAll}
          />
          <Button variant="ghost" size="sm" onClick={() => setRevealed((r) => !r)}>
            <span className="label">{revealed ? 'Hide' : 'Show'}</span>
          </Button>
          <CopyButton size="sm" text={privateLink} />
        </div>
        {!connected && (
          <div className="note">
            <Icon name="alert" />
            <span>Connect an ad platform above first. Until then, your AI will be told the account isn&apos;t connected.</span>
          </div>
        )}
        <Tabs items={clientTabs(serverUrl, privateLink, brand)} />
      </CardBody>
    </div>
  );
}
