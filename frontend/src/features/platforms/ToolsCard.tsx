import { useState } from 'react';
import type { PlatformDetail } from '../../api/types.ts';
import { Badge } from '../../components/Badge.tsx';
import { Button } from '../../components/Button.tsx';
import { Card, CardBody, CardHead } from '../../components/Card.tsx';
import { FilterChips } from '../../components/FilterChips.tsx';

type Show = 'all' | 'read' | 'write';

/** Before a search or filter, show this many and a "Show all" button. */
const FIRST = 6;

/** The tools the AI gets for this platform, as it sees them. Write tools change the platform; MCP clients ask
 * the person before running them. */
export function ToolsCard({ p }: { p: PlatformDetail }) {
  const [q, setQ] = useState('');
  const [show, setShow] = useState<Show>('all');
  const [all, setAll] = useState(false);
  const writes = p.toolList.filter((t) => !t.readOnly).length;
  const needle = q.trim().toLowerCase();
  const matching = p.toolList.filter(
    (t) =>
      (show === 'all' || (show === 'read') === t.readOnly) &&
      (!needle || `${t.name} ${t.title} ${t.description}`.toLowerCase().includes(needle)),
  );
  const collapsed = !all && !needle && show === 'all' && matching.length > FIRST + 2;
  const tools = collapsed ? matching.slice(0, FIRST) : matching;

  return (
    <Card>
      <CardHead title="Tools" icon="bolt" right={<Badge plain>{p.toolList.length}</Badge>} />
      <CardBody>
        {!p.toolsAvailable ? (
          <div className="empty">The {p.name} tools are starting. Reload in a moment.</div>
        ) : (
          <>
            <p className="small muted">
              {p.connection ? 'Your AI has these now.' : `Your AI gets these once ${p.name} is connected.`}{' '}
              {writes > 0 &&
                `${writes} of them change things in ${p.name}; your AI app asks you before running one.`}
            </p>
            <div className="filters mt-12">
              <input
                className="input"
                type="search"
                placeholder="Search tools"
                aria-label="Search tools"
                value={q}
                onChange={(e) => setQ(e.target.value)}
              />
              <FilterChips
                label="Filter tools"
                value={show}
                onChange={setShow}
                options={[
                  { key: 'all', label: 'All' },
                  { key: 'read', label: 'Read' },
                  { key: 'write', label: 'Changes' },
                ]}
              />
            </div>
            <ul className="tool-list">
              {tools.map((t) => (
                <li key={t.name}>
                  <details>
                    <summary>
                      <span className="tool-name">
                        <b>{t.title}</b>
                        {!t.readOnly && <Badge tone="warn">changes</Badge>}
                      </span>
                      <span className="small muted">{t.summary}</span>
                    </summary>
                    <div className="tool-details">
                      <div className="small faint">
                        Tool name: <code>{t.name}</code>
                      </div>
                      <pre className="tool-description">{t.description}</pre>
                    </div>
                  </details>
                </li>
              ))}
            </ul>
            {collapsed && (
              <Button variant="ghost" size="sm" className="mt-12" onClick={() => setAll(true)}>
                Show all {matching.length} tools
              </Button>
            )}
            {!tools.length && <div className="empty">No tool matches.</div>}
          </>
        )}
      </CardBody>
    </Card>
  );
}
