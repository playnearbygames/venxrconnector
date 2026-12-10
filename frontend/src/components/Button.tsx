import type { AnchorHTMLAttributes, ButtonHTMLAttributes, ReactNode } from 'react';
import { Link, type LinkProps } from 'react-router';

export interface ButtonLook {
  /** primary = brand colour (default). */
  variant?: 'primary' | 'ghost' | 'danger' | 'dark' | 'light';
  size?: 'sm' | 'lg';
  block?: boolean;
  className?: string;
}

export const btnClass = ({ variant = 'primary', size, block, className }: ButtonLook) =>
  ['btn', variant !== 'primary' && `btn-${variant}`, size && `btn-${size}`, block && 'btn-block', className]
    .filter(Boolean)
    .join(' ');

type ButtonProps = ButtonLook & ButtonHTMLAttributes<HTMLButtonElement>;

export function Button({ variant, size, block, className, type = 'button', ...rest }: ButtonProps) {
  return <button type={type} className={btnClass({ variant, size, block, className })} {...rest} />;
}

/** In-app navigation styled as a button. */
export function ButtonLink({ variant, size, block, className, ...rest }: ButtonLook & LinkProps) {
  return <Link className={btnClass({ variant, size, block, className })} {...rest} />;
}

/**
 * Full page navigation styled as a button: backend redirects (/connect/meta, /auth/google/start) and mailto.
 * Without href it renders as a disabled button-looking link.
 */
export function ButtonAnchor({
  variant,
  size,
  block,
  className,
  children,
  ...rest
}: ButtonLook & AnchorHTMLAttributes<HTMLAnchorElement> & { children: ReactNode }) {
  return (
    <a className={btnClass({ variant, size, block, className })} aria-disabled={rest.href ? undefined : true} {...rest}>
      {children}
    </a>
  );
}
