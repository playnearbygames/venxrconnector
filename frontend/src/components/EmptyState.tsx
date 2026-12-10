import type { ReactNode } from 'react';
import { Icon, type IconName } from './Icon.tsx';

/** Inline "nothing here" text inside a card or table. */
export function Empty({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={['empty', className].filter(Boolean).join(' ')}>{children}</div>;
}

/** Table row spanning every column with an empty message. */
export function EmptyRow({ cols, children }: { cols: number; children: ReactNode }) {
  return (
    <tr>
      <td colSpan={cols} className="empty">
        {children}
      </td>
    </tr>
  );
}

/** Centred empty state with an icon tile, heading, text and an action (e.g. "Connect your Meta ad accounts"). */
export function EmptyState({
  icon = 'plug',
  title,
  children,
  action,
}: {
  icon?: IconName;
  title: ReactNode;
  children: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="connect-empty">
      <div className="icon-tile">
        <Icon name={icon} size={24} />
      </div>
      <h3>{title}</h3>
      <p className="muted">{children}</p>
      {action}
    </div>
  );
}
