import type { ReactNode } from 'react';

export function PageHead({ title, sub, right }: { title: ReactNode; sub: ReactNode; right?: ReactNode }) {
  return (
    <div className="page-head">
      <div>
        <h1>{title}</h1>
        <p className="muted">{sub}</p>
      </div>
      {right}
    </div>
  );
}

/** Admin KPI tile. */
export function Kpi({ label, value, hint, warn }: { label: string; value: ReactNode; hint?: ReactNode; warn?: boolean }) {
  return (
    <div className={warn ? 'kpi warn' : 'kpi'}>
      <div className="l">{label}</div>
      <div className="v">{value}</div>
      {hint ? <div className="h">{hint}</div> : null}
    </div>
  );
}

/** App stat tile ("Tool calls, all time"). */
export function Stat({ value, label }: { value: ReactNode; label: ReactNode }) {
  return (
    <div className="stat">
      <div className="v">{value}</div>
      <div className="l">{label}</div>
    </div>
  );
}
