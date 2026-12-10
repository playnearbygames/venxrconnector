/** Usage bar: brand colour, amber from 80%, red at 100%. Widths are set through the CSSOM (no style attribute in HTML). */
export function Meter({ pct, tone = true, className }: { pct: number; tone?: boolean; className?: string }) {
  const level = tone ? (pct >= 100 ? 'full' : pct >= 80 ? 'warn' : '') : '';
  return (
    <div className={['meter', level, className].filter(Boolean).join(' ')}>
      <div style={{ width: `${Math.max(0, Math.min(100, pct))}%` }} />
    </div>
  );
}

/** Label row + meter, as on the plan usage card. */
export function MeterRow({ label, value, pct, tone }: { label: string; value: string; pct: number; tone?: boolean }) {
  return (
    <div className="meter-row">
      <div className="small split-row">
        <span>{label}</span>
        <b>{value}</b>
      </div>
      <Meter pct={pct} tone={tone} />
    </div>
  );
}
