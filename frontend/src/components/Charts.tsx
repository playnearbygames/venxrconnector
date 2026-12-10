import type { ReactNode } from 'react';
import { fmtDate, num } from '../lib/format.ts';

export interface Series<K extends string> {
  key: K;
  label: string;
  /** s-ok, s-err, s-warn or s-brand (colours come from the theme). */
  cls: string;
}

/** Stacked daily bars drawn to one scale, with a date axis and a legend. */
export function StackedBars<K extends string>({
  days,
  series,
  height = 120,
}: {
  days: ({ day: string } & Record<K, number>)[];
  series: Series<K>[];
  height?: number;
}) {
  const totals = days.map((d) => series.reduce((s, { key }) => s + (d[key] ?? 0), 0));
  const max = Math.max(1, ...totals);
  const w = 100 / Math.max(1, days.length);
  return (
    <>
      <svg
        className={`chart chart-h${height}`}
        viewBox={`0 0 100 ${height}`}
        preserveAspectRatio="none"
        role="img"
        aria-label={`Daily values, last ${days.length} days`}
      >
        <line className="grid" x1="0" x2="100%" y1={height / 2} y2={height / 2} />
        {days.map((d, i) => {
          let y = height;
          return series.map(({ key, cls }) => {
            const v = d[key] ?? 0;
            if (!v) return null;
            const h = Math.max(1.5, (v / max) * (height - 4));
            y -= h;
            return (
              <rect
                key={`${d.day}-${key}`}
                className={cls}
                x={`${(i * w + w * 0.15).toFixed(2)}%`}
                y={y.toFixed(1)}
                width={`${(w * 0.7).toFixed(2)}%`}
                height={h.toFixed(1)}
              >
                <title>{`${fmtDate(d.day)}: ${v} ${key}`}</title>
              </rect>
            );
          });
        })}
      </svg>
      <div className="chart-axis">
        <span>{fmtDate(days[0]?.day)}</span>
        <span className="tnum">max {num(max)}/day</span>
        <span>Today</span>
      </div>
      <div className="legend">
        {series.map(({ key, label, cls }) => (
          <span key={key}>
            <i className={cls} />
            {label}
          </span>
        ))}
      </div>
    </>
  );
}

/** Horizontal bar with a label and value, scaled to `max`. */
export function HBar({ label, value, max, extra }: { label: ReactNode; value: number; max: number; extra?: ReactNode }) {
  return (
    <div className="hbar">
      <div className="hl">
        <span>{label}</span>
        <span className="tnum">
          {num(value)}
          {extra}
        </span>
      </div>
      <div className="ht">
        <div style={{ width: `${max ? Math.max(2, (value / max) * 100) : 0}%` }} />
      </div>
    </div>
  );
}

/** Simple vertical bars (tool calls per day, calls per hour). Zero values show as a thin grey stub. */
export function Bars({
  values,
  className = 'bars',
  label,
  title,
  minPct = 4,
}: {
  values: number[];
  className?: 'bars' | 'hours';
  label: string;
  title: (index: number, value: number) => string;
  minPct?: number;
}) {
  const max = Math.max(1, ...values);
  return (
    <div className={className} role="img" aria-label={label}>
      {values.map((v, i) => (
        <div
          key={i}
          className={v ? undefined : 'zero'}
          title={title(i, v)}
          style={{ height: `${v ? Math.max(Math.round((v / max) * 100), minPct) : 3}%` }}
        />
      ))}
    </div>
  );
}
