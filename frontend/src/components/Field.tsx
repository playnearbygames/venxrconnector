import { useState, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes } from 'react';

interface FieldProps extends InputHTMLAttributes<HTMLInputElement> {
  id: string;
  label: ReactNode;
  /** Rendered inside the label, floated right (e.g. "Forgot password?"). */
  labelExtra?: ReactNode;
  labelClassName?: string;
}

export function Field({ id, label, labelExtra, labelClassName, className, ...input }: FieldProps) {
  return (
    <>
      <label htmlFor={id} className={labelClassName}>
        {label}
        {labelExtra}
      </label>
      <input id={id} name={id} className={['input', className].filter(Boolean).join(' ')} {...input} />
    </>
  );
}

/** Password input with a Show / Hide toggle. */
export function PasswordField({ id, label, labelExtra, labelClassName, ...input }: Omit<FieldProps, 'type'>) {
  const [shown, setShown] = useState(false);
  return (
    <>
      <label htmlFor={id} className={labelClassName}>
        {label}
        {labelExtra}
      </label>
      <div className="pw">
        <input id={id} name={id} className="input" type={shown ? 'text' : 'password'} {...input} />
        <button
          type="button"
          className="pw-toggle"
          aria-label={shown ? 'Hide password' : 'Show password'}
          onClick={() => setShown((s) => !s)}
        >
          <span className="label">{shown ? 'Hide' : 'Show'}</span>
        </button>
      </div>
    </>
  );
}

/** <select> with the shared input look. */
export function Select({
  options,
  className,
  ...rest
}: { options: [value: string, label: string][] } & SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select className={['input', className].filter(Boolean).join(' ')} {...rest}>
      {options.map(([v, l]) => (
        <option key={v} value={v}>
          {l}
        </option>
      ))}
    </select>
  );
}
