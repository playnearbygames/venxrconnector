import type { ReactNode } from 'react';

export type Tone = 'ok' | 'warn' | 'danger' | 'blocked';

export function Badge({
  tone,
  plain,
  title,
  children,
}: {
  tone?: Tone;
  plain?: boolean;
  title?: string;
  children: ReactNode;
}) {
  return (
    <span className={['badge', tone, plain && 'plain'].filter(Boolean).join(' ')} title={title}>
      {children}
    </span>
  );
}

/** success / blocked / error badge for a tool call. */
export function StatusBadge({ status, title }: { status: string; title?: string }) {
  if (status === 'success') return <Badge tone="ok">success</Badge>;
  if (status === 'blocked') return <Badge tone="blocked">blocked</Badge>;
  return (
    <Badge tone="danger" title={title}>
      error
    </Badge>
  );
}

const OK_STATUSES = ['ACTIVE', 'ENABLED'];
const BAD_STATUSES = ['DISABLED', 'CLOSED', 'UNSETTLED', 'CANCELED', 'SUSPENDED'];

/** Status of an ad account as the platform reports it (ACTIVE, CLOSED, PENDING_RISK_REVIEW…). */
export function AccountStatusBadge({ status }: { status: string }) {
  const tone = OK_STATUSES.includes(status) ? 'ok' : BAD_STATUSES.includes(status) ? 'danger' : 'warn';
  return <Badge tone={tone}>{status.replace(/_/g, ' ').toLowerCase()}</Badge>;
}
