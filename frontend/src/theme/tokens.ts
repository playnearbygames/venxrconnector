import { type Base, PALETTES, type PaletteName } from './palettes.ts';

/** Colour maths and CSS token derivation. Used at build time (vite.theme-plugin.ts) to write the token CSS. */

type RGB = [number, number, number];

const toRgb = (hex: string): RGB => {
  const h = hex.replace('#', '');
  const f = h.length === 3 ? [...h].map((c) => c + c).join('') : h;
  return [0, 2, 4].map((i) => parseInt(f.slice(i, i + 2), 16)) as RGB;
};

const toHex = (c: RGB) =>
  '#' +
  c
    .map((v) =>
      Math.round(Math.max(0, Math.min(255, v)))
        .toString(16)
        .padStart(2, '0'),
    )
    .join('');

/** `a` mixed with `b`; t = share of b (0..1). */
export const mix = (a: string, b: string, t: number) => {
  const x = toRgb(a);
  const y = toRgb(b);
  return toHex([0, 1, 2].map((i) => x[i]! * (1 - t) + y[i]! * t) as RGB);
};

const rgba = (hex: string, alpha: number) => `rgba(${toRgb(hex).join(',')},${alpha})`;

const luminance = (hex: string) => {
  const [r, g, b] = toRgb(hex).map((v) => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  }) as RGB;
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};

/** WCAG contrast ratio between two colours (1..21). */
export const contrast = (a: string, b: string) => {
  const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p) as [number, number];
  return (x + 0.05) / (y + 0.05);
};

/** Moves `color` toward `toward` until it reaches `ratio` against every background (or gives up at the end). */
export function ensure(color: string, backgrounds: string[], toward: string, ratio = 4.5) {
  let c = color;
  for (let t = 0; t <= 1.0001 && backgrounds.some((bg) => contrast(c, bg) < ratio); t += 0.04) c = mix(color, toward, t);
  return c;
}

/** All CSS tokens for one mode, derived from the five base colours. */
export function tokens(b: Base, mode: 'light' | 'dark'): Record<string, string> {
  const dark = mode === 'dark';
  const surface2 = dark ? mix(b.bg, '#000000', 0.18) : mix(b.bg, b.text, 0.04);
  const surface3 = dark ? mix(b.surface, b.text, 0.08) : mix(b.bg, b.text, 0.08);
  const brandSoft = mix(b.bg, b.brand, dark ? 0.2 : 0.12);
  const readable = [b.bg, b.surface, surface2];
  // Button label: whichever of white / near-black reads better on the brand colour.
  const brandInk = contrast('#ffffff', b.brand) >= contrast('#141413', b.brand) ? '#ffffff' : '#141413';
  const ok = dark ? '#7cc48a' : '#2f6f3e';
  const warn = dark ? '#e3b25c' : '#8a5410';
  const danger = dark ? '#ee8a77' : '#b0372a';
  return {
    bg: b.bg,
    surface: b.surface,
    'surface-2': surface2,
    'surface-3': surface3,
    text: b.text,
    muted: ensure(mix(b.text, b.bg, 0.32), readable, b.text),
    faint: ensure(mix(b.text, b.bg, 0.5), readable, b.text),
    border: mix(b.bg, b.text, dark ? 0.14 : 0.1),
    'border-strong': mix(b.bg, b.text, dark ? 0.22 : 0.18),
    brand: b.brand,
    'brand-hover': mix(b.brand, dark ? '#ffffff' : '#000000', 0.12),
    'brand-ink': brandInk,
    'brand-soft': brandSoft,
    'brand-text': ensure(b.brand, [b.bg, b.surface, brandSoft], b.text),
    warm: b.highlight,
    'warm-soft': mix(b.bg, b.highlight, dark ? 0.16 : 0.1),
    ink: dark ? mix(b.bg, '#000000', 0.35) : b.text,
    'ink-text': dark ? b.text : b.bg,
    'ink-muted': mix(dark ? b.text : b.bg, dark ? b.bg : b.text, 0.3),
    ok: ensure(ok, [mix(b.bg, ok, 0.12)], b.text),
    'ok-soft': mix(b.bg, ok, dark ? 0.16 : 0.12),
    warn: ensure(warn, [mix(b.bg, warn, 0.12)], b.text),
    'warn-soft': mix(b.bg, warn, dark ? 0.16 : 0.12),
    danger: ensure(danger, [mix(b.bg, danger, 0.12)], b.text),
    'danger-soft': mix(b.bg, danger, dark ? 0.16 : 0.12),
    code: dark ? mix(b.bg, '#000000', 0.18) : mix(b.bg, b.text, 0.025),
    'glow-1': rgba(b.brand, 0.14),
    'glow-2': rgba(b.highlight, dark ? 0.1 : 0.16),
    'glow-3': rgba(b.brand, 0.07),
    'glow-band-1': rgba(b.brand, 0.35),
    'glow-band-2': rgba(b.highlight, 0.18),
  };
}

const block = (t: Record<string, string>) =>
  Object.entries(t)
    .map(([k, v]) => `--${k}:${v};`)
    .join('');

/** The three-state theme blocks: light by default, dark by OS setting or a data-theme="dark" attribute. */
export function paletteCss(name: PaletteName): string {
  const p = PALETTES[name];
  const light = block(tokens(p.light, 'light'));
  const dark = block(tokens(p.dark, 'dark')) + 'color-scheme:dark;';
  return `:root{${light}}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){${dark}}}
:root[data-theme="dark"]{${dark}}
`;
}
