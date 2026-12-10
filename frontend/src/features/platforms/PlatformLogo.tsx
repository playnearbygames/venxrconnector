import type { ConnectorPlatform } from '../../api/types.ts';

/** The platform's badge: its initial on its brand colour. */
export function PlatformLogo({ p, size = 36 }: { p: Pick<ConnectorPlatform, 'name' | 'color' | 'short'>; size?: number }) {
  return (
    <span
      className="platform-logo"
      style={{ background: p.color, width: size, height: size, fontSize: Math.round(size * 0.45) }}
      aria-hidden
      title={p.name}
    >
      {p.short}
    </span>
  );
}
