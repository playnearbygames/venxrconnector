import { useState, type ReactNode } from 'react';
import { Link } from 'react-router';
import { BrandIcon } from '../../components/BrandIcon.tsx';
import { CopyButton } from '../../components/CopyButton.tsx';
import { Icon } from '../../components/Icon.tsx';
import { serverKey } from '../../lib/site.ts';
import type { Brand } from '../../theme/brandIcons.ts';

interface Guide {
  id: string;
  logo: Brand;
  label: string;
  title: string;
  steps: [title: string, detail: ReactNode][];
}

function guides(brand: string, server: string): Guide[] {
  return [
    {
      id: 'claude',
      logo: 'claude',
      label: 'Claude',
      title: `Connect ${brand} to Claude`,
      steps: [
        ['Add a custom connector', 'Settings › Connectors › Add custom connector. Paste the server URL below.'],
        ['Sign in and approve', `Click Connect, log in to ${brand} and allow access.`],
        ['Turn it on in a chat', 'Enable the connector from the tools menu, then ask your first question.'],
      ],
    },
    {
      id: 'chatgpt',
      logo: 'openai',
      label: 'ChatGPT',
      title: `Connect ${brand} to ChatGPT`,
      steps: [
        ['Turn on developer mode', 'Settings › Apps & Connectors › Advanced settings.'],
        ['Create the connector', 'Click Create, paste the server URL below and choose OAuth.'],
        ['Approve and chat', `Log in to ${brand}, allow access, then pick it in a new chat.`],
      ],
    },
    {
      id: 'code',
      logo: 'claudecode',
      label: 'Claude Code',
      title: `Connect ${brand} to Claude Code`,
      steps: [
        [
          'Add the server',
          <>
            Run{' '}
            <code>
              claude mcp add --transport http {serverKey(brand)} {server}
            </code>
          </>,
        ],
        [
          'Authenticate',
          <>
            Type <code>/mcp</code>, pick the server and choose Authenticate.
          </>,
        ],
        ['Ask in your terminal', 'Reports, audits and bulk edits right next to your code.'],
      ],
    },
    {
      id: 'cursor',
      logo: 'cursor',
      label: 'Cursor',
      title: `Connect ${brand} to Cursor`,
      steps: [
        ['Copy your private link', 'Dashboard › Connect your AI › Private link.'],
        [
          'Add it to mcp.json',
          <>
            Settings › MCP › Add server, or edit <code>.cursor/mcp.json</code>.
          </>,
        ],
        ['Use it in agent mode', 'The tools appear in Cursor’s agent automatically.'],
      ],
    },
    {
      id: 'n8n',
      logo: 'n8n',
      label: 'n8n / API',
      title: `Use ${brand} from n8n or your code`,
      steps: [
        [
          'Copy your API token',
          <>
            Your private link’s secret starts with <code>vxr_</code>.
          </>,
        ],
        [
          'Call the server',
          <>
            POST JSON-RPC to <code>{server}</code> with <code>Authorization: Bearer vxr_…</code>
          </>,
        ],
        ['Automate', 'Schedule reports, alerts and budget rules on top of the same tools.'],
      ],
    },
  ];
}

/** Client switcher with three-step setup guides. */
export function Quickstart({ brand, server }: { brand: string; server: string }) {
  const list = guides(brand, server);
  const [active, setActive] = useState(list[0]!.id);
  return (
    <div className="qs">
      <div className="qs-tabs" role="tablist">
        {list.map((g) => (
          <button
            key={g.id}
            type="button"
            role="tab"
            aria-selected={g.id === active}
            aria-controls={`qs-${g.id}`}
            onClick={() => setActive(g.id)}
          >
            <BrandIcon name={g.logo} size={15} />
            {g.label}
          </button>
        ))}
      </div>
      {list.map((g) => (
        <div key={g.id} className="card qs-card" role="tabpanel" id={`qs-${g.id}`} hidden={g.id !== active}>
          <span className="kicker">Quickstart</span>
          <h3>{g.title}</h3>
          <ol className="qs-steps">
            {g.steps.map(([t, d], n) => (
              <li key={t}>
                <span className="n">{n + 1}</span>
                <div>
                  <b>{t}</b>
                  <span>{d}</span>
                </div>
              </li>
            ))}
          </ol>
          <div className="try">
            <span className="lbl">Server URL</span>
            <code>{server}</code>
            <CopyButton variant="ghost" size="sm" iconSize={13} text={server} />
          </div>
          <div className="try mt-10">
            <span className="lbl">Try</span>
            <code>List my ad accounts and yesterday&apos;s spend for each</code>
          </div>
        </div>
      ))}
      <p className="small muted center mt-16">
        <Link to="/docs">
          All setup guides <Icon name="arrow" size={13} />
        </Link>
      </p>
    </div>
  );
}
