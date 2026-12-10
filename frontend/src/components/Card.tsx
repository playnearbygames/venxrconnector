import type { HTMLAttributes, ReactNode } from 'react';
import { Icon, type IconName } from './Icon.tsx';

export function Card({ className, pad, ...rest }: HTMLAttributes<HTMLDivElement> & { pad?: boolean }) {
  return <div className={['card', pad && 'card-pad', className].filter(Boolean).join(' ')} {...rest} />;
}

/** Card header: a title (optionally with an icon tile) on the left, anything on the right. */
export function CardHead({ title, icon, right }: { title: ReactNode; icon?: IconName; right?: ReactNode }) {
  return (
    <div className="card-head">
      <h2>
        {icon && (
          <span className="icon-tile">
            <Icon name={icon} size={18} />
          </span>
        )}
        {title}
      </h2>
      {right}
    </div>
  );
}

export function CardBody({ className, ...rest }: HTMLAttributes<HTMLDivElement>) {
  return <div className={['card-body', className].filter(Boolean).join(' ')} {...rest} />;
}

/** Small heading used inside padded side cards ("Try asking", "Sessions", …). */
export function CardTitle({ children, className }: { children: ReactNode; className?: string }) {
  return <h2 className={['card-title', className].filter(Boolean).join(' ')}>{children}</h2>;
}
