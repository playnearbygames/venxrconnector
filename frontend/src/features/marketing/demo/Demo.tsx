import { useCallback, useEffect, useRef, useState, type CSSProperties } from 'react';
import { BrandIcon } from '../../../components/BrandIcon.tsx';
import { Icon } from '../../../components/Icon.tsx';
import type { Brand } from '../../../theme/brandIcons.ts';
import {
  ChatGptSkin,
  ClaudeSkin,
  CLIENT_ADDR,
  type ClientId,
  CursorSkin,
  type DemoPlatform,
  type SkinProps,
} from './skins.tsx';
import { useDemoPlayer, type DemoScript } from './useDemoPlayer.ts';
import { demoView } from './view.ts';

/** The question names every platform the demo reads from. */
function questionFor(google: boolean, extra?: DemoPlatform): string {
  const names = ['Meta', ...(google ? ['Google'] : []), ...(extra ? [extra.name] : [])];
  const list = names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names.at(-1)}` : names[0];
  return `Which campaigns wasted the most money last week? Check ${list}.`;
}

const CLIENTS: { id: ClientId; brand: Brand; label: string; skinClass: string }[] = [
  { id: 'claude', brand: 'claude', label: 'Claude', skinClass: 'skin-claude' },
  { id: 'chatgpt', brand: 'openai', label: 'ChatGPT', skinClass: 'skin-gpt' },
  { id: 'cursor', brand: 'cursor', label: 'Cursor', skinClass: 'skin-cursor' },
];

const SKINS = { claude: ClaudeSkin, chatgpt: ChatGptSkin, cursor: CursorSkin };

const STAGES = ['Connect', 'Ask', 'Approve'];

/**
 * Hero demo: connecting venxr to Claude, ChatGPT or Cursor and using it. Renders the finished conversation
 * (pre-rendered HTML, reduced motion) and replays Connect → Ask → Approve once it is mostly on screen.
 */
export function Demo({
  brand,
  mcpUrl,
  total,
  google,
  extra,
}: {
  brand: string;
  mcpUrl: string;
  total: number;
  google: boolean;
  /** One more ad platform to read from, to show the AI working across platforms. */
  extra?: DemoPlatform;
}) {
  const question = questionFor(google, extra);
  const [client, setClient] = useState<ClientId>('claude');
  const { state, play, visible } = useDemoPlayer();
  const stageRef = useRef<HTMLDivElement>(null);
  const threadRef = useRef<HTMLDivElement>(null);

  const name = `${brand} Ads`;
  const scriptFor = useCallback(
    (c: ClientId): DemoScript => ({
      name: c === 'cursor' ? 'venxr-ads' : name,
      url: mcpUrl,
      ask: question,
      calls: { calls1: 1 + Number(google) + Number(!!extra), calls2: 1 + Number(google) },
    }),
    [name, mcpUrl, google, extra, question],
  );
  // The observer callback needs the client chosen last, without re-subscribing on every click.
  const clientRef = useRef<ClientId>('claude');

  // Play when the demo is mostly on screen.
  useEffect(() => {
    const el = stageRef.current;
    if (!el || typeof IntersectionObserver === 'undefined') return;
    const io = new IntersectionObserver(
      ([entry]) => {
        const was = visible.current;
        visible.current = Boolean(entry?.isIntersecting);
        if (visible.current && !was) void play(scriptFor(clientRef.current));
      },
      { threshold: 0.55 },
    );
    io.observe(el);
    return () => io.disconnect();
  }, [play, visible, scriptFor]);

  // Keep the newest message in view while the conversation grows.
  useEffect(() => {
    const t = threadRef.current;
    if (t && state.scene === 'chat' && state.progress) t.scrollTo({ top: t.scrollHeight, behavior: 'smooth' });
  }, [state.hidden, state.typed.ask, state.scene, state.progress]);

  const choose = (id: ClientId) => {
    clientRef.current = id;
    setClient(id);
    void play(scriptFor(id));
  };

  const host = (() => {
    try {
      return new URL(mcpUrl).host;
    } catch {
      return mcpUrl;
    }
  })();
  const Skin = SKINS[client];
  const skinProps: SkinProps = { v: demoView(state), brand, name, url: mcpUrl, host, total, google, extra, question, threadRef };
  const meta = CLIENTS.find((c) => c.id === client) ?? CLIENTS[0]!;
  const addr = CLIENT_ADDR[client][state.scene];
  const stageClass = (i: number) => (state.progress ? i === state.progress.stage : i === STAGES.length - 1) ? 'cur' : undefined;
  const stageFill = (i: number): CSSProperties | undefined => {
    if (!state.progress) return undefined;
    const p = i < state.progress.stage ? 100 : i === state.progress.stage ? state.progress.pct : 0;
    return { '--p': `${p}%` } as CSSProperties;
  };

  return (
    <div className="demo">
      <div className="demo-tabs" role="tablist" aria-label="AI client">
        {CLIENTS.map((c) => (
          <button key={c.id} type="button" role="tab" aria-selected={c.id === client} onClick={() => choose(c.id)}>
            <span className="logo-chip">
              <BrandIcon name={c.brand} size={15} />
            </span>
            {c.label}
          </button>
        ))}
      </div>
      <div className="demo-stage" ref={stageRef} aria-label={`Product demo: connecting ${brand} to an AI client and using it`}>
        <div className={`win skin ${meta.skinClass}`}>
          <div className="win-bar">
            <span className="dots">
              <i />
              <i />
              <i />
            </span>
            <span className="addr">{addr}</span>
          </div>
          <div className="win-body">
            <Skin {...skinProps} />
          </div>
        </div>
      </div>
      <div className="demo-foot">
        <div className="steps-ind">
          {STAGES.map((label, i) => (
            <span key={label} className={stageClass(i)}>
              <b>{label}</b>
              <i style={stageFill(i)} />
            </span>
          ))}
        </div>
        <button type="button" onClick={() => void play(scriptFor(client))}>
          <Icon name="refresh" size={12} /> Replay
        </button>
      </div>
    </div>
  );
}
