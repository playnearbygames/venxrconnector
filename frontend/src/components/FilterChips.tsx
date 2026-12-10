/**
 * A row of toggle chips for filtering a list ("All", "Connected", "Ad platforms", …). One is pressed at a time.
 * On phones the row scrolls sideways instead of wrapping onto several lines.
 */
export function FilterChips<K extends string>({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: { key: K; label: string }[];
  value: K;
  onChange: (key: K) => void;
}) {
  return (
    <div className="chips" role="group" aria-label={label}>
      {options.map((o) => (
        <button key={o.key} type="button" aria-pressed={value === o.key} className="chip" onClick={() => onChange(o.key)}>
          {o.label}
        </button>
      ))}
    </div>
  );
}
