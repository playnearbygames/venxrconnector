import { useEffect, useRef, useState, type ReactNode } from 'react';
import { btnClass, type ButtonLook } from './Button.tsx';
import { Icon } from './Icon.tsx';

/** Copies `text` to the clipboard, then shows "Copied!" for a moment. */
export function useCopy() {
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const copy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      // Clipboard blocked (insecure context, permissions): the text is still selectable on the page.
    }
    setCopied(true);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setCopied(false), 1400);
  };
  return { copied, copy };
}

export function CopyButton({
  text,
  label = 'Copy',
  iconSize = 14,
  ...look
}: ButtonLook & { text: string; label?: ReactNode; iconSize?: number }) {
  const { copied, copy } = useCopy();
  return (
    <button type="button" className={btnClass(look)} onClick={() => void copy(text)}>
      <Icon name="copy" size={iconSize} />
      <span className="label">{copied ? 'Copied!' : label}</span>
    </button>
  );
}
