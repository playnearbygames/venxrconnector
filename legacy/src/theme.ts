/**
 * ============================================================================
 *  COLOURS: the only place to change the site's colours.
 * ============================================================================
 *
 *  1. Pick a preset:   set PALETTE=forest in .env (or change DEFAULT_PALETTE below).
 *  2. Or make your own: edit the `custom` entry and set PALETTE=custom.
 *  3. Try one without restarting: add ?palette=ocean to any page URL (not in production).
 *
 *  Each palette needs just five colours per mode:
 *    bg         page background
 *    surface    cards, inputs, windows
 *    text       main text colour
 *    brand      buttons, links, active states, the logo
 *    highlight  the emphasised words in headlines
 *
 *  Everything else (secondary text, borders, hover states, tints, glows, button text colour)
 *  is derived from those five, and secondary text, links and button labels are adjusted
 *  automatically until they meet the WCAG AA contrast ratio of 4.5:1.
 */

export interface Base {
  bg: string;
  surface: string;
  text: string;
  brand: string;
  highlight: string;
}

export interface Palette {
  label: string;
  description: string;
  light: Base;
  dark: Base;
}

export const PALETTES = {
  clay: {
    label: 'Clay',
    description: 'Warm ivory with a clay-orange accent, in the style of Claude.',
    light: { bg: '#faf9f5', surface: '#ffffff', text: '#141413', brand: '#a94f2c', highlight: '#c6613f' },
    dark: { bg: '#262624', surface: '#30302e', text: '#faf9f5', brand: '#d97757', highlight: '#e08a6a' },
  },
  ocean: {
    label: 'Ocean',
    description: 'Cool slate with a confident blue: the classic trustworthy SaaS look.',
    light: { bg: '#f6f8fb', surface: '#ffffff', text: '#0f172a', brand: '#1d4ed8', highlight: '#0e7490' },
    dark: { bg: '#0b1220', surface: '#111a2e', text: '#e8edf7', brand: '#6b93ff', highlight: '#4fc3d9' },
  },
  forest: {
    label: 'Forest',
    description: 'Soft sage neutrals with deep green and an amber highlight. Calm, money-positive.',
    light: { bg: '#f6f7f3', surface: '#ffffff', text: '#15201a', brand: '#2f6b4f', highlight: '#b7791f' },
    dark: { bg: '#141a16', surface: '#1b231e', text: '#e9efe9', brand: '#6fbf94', highlight: '#e3aa4f' },
  },
  graphite: {
    label: 'Graphite',
    description: 'Near-monochrome with black buttons and one electric-blue highlight. Minimal and premium.',
    light: { bg: '#fafafa', surface: '#ffffff', text: '#0a0a0a', brand: '#111111', highlight: '#2563eb' },
    dark: { bg: '#0b0b0c', surface: '#151517', text: '#f2f2f3', brand: '#f2f2f3', highlight: '#7aa2ff' },
  },
  plum: {
    label: 'Plum',
    description: 'Blush neutrals with a deep berry accent and a coral highlight. Bold and memorable.',
    light: { bg: '#fbf8fa', surface: '#ffffff', text: '#1d1420', brand: '#8e2c6b', highlight: '#d0532f' },
    dark: { bg: '#1a1219', surface: '#241a23', text: '#f6edf3', brand: '#e07bb8', highlight: '#f08a68' },
  },
  /** Your own palette: replace these ten values and set PALETTE=custom. */
  custom: {
    label: 'Custom',
    description: 'Edit this one.',
    light: { bg: '#faf9f5', surface: '#ffffff', text: '#141413', brand: '#a94f2c', highlight: '#c6613f' },
    dark: { bg: '#262624', surface: '#30302e', text: '#faf9f5', brand: '#d97757', highlight: '#e08a6a' },
  },
} satisfies Record<string, Palette>;

export type PaletteName = keyof typeof PALETTES;

/** The palette used when PALETTE isn't set in .env. */
const DEFAULT_PALETTE: PaletteName = 'graphite';

export const isPalette = (v: unknown): v is PaletteName => typeof v === 'string' && v in PALETTES;
export const ACTIVE_PALETTE: PaletteName = isPalette(process.env.PALETTE) ? process.env.PALETTE : DEFAULT_PALETTE;

// ============================================================================
// Derivation (no need to edit below this line)
// ============================================================================

type RGB = [number, number, number];
const toRgb = (hex: string): RGB => {
  const h = hex.replace('#', '');
  const f = h.length === 3 ? h.split('').map((c) => c + c).join('') : h;
  return [0, 2, 4].map((i) => parseInt(f.slice(i, i + 2), 16)) as RGB;
};
const toHex = (c: RGB) => '#' + c.map((v) => Math.round(Math.max(0, Math.min(255, v))).toString(16).padStart(2, '0')).join('');
/** a mixed with b; t = share of b (0..1). */
const mix = (a: string, b: string, t: number) => {
  const x = toRgb(a), y = toRgb(b);
  return toHex([0, 1, 2].map((i) => x[i]! * (1 - t) + y[i]! * t) as RGB);
};
const rgba = (hex: string, alpha: number) => `rgba(${toRgb(hex).join(',')},${alpha})`;
const luminance = (hex: string) => {
  const [r, g, b] = toRgb(hex).map((v) => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r! + 0.7152 * g! + 0.0722 * b!;
};
export const contrast = (a: string, b: string) => {
  const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p);
  return (x! + 0.05) / (y! + 0.05);
};
/** Moves `color` toward `toward` until it reaches `ratio` against every background (or gives up at the end). */
function ensure(color: string, backgrounds: string[], toward: string, ratio = 4.5) {
  let c = color;
  for (let t = 0; t <= 1.0001 && backgrounds.some((bg) => contrast(c, bg) < ratio); t += 0.04) c = mix(color, toward, t);
  return c;
}

/** All CSS tokens for one mode, derived from the five base colours. */
export function tokens(b: Base, mode: 'light' | 'dark') {
  const dark = mode === 'dark';
  const surface2 = dark ? mix(b.bg, '#000000', 0.18) : mix(b.bg, b.text, 0.04);
  const surface3 = dark ? mix(b.surface, b.text, 0.08) : mix(b.bg, b.text, 0.08);
  const border = mix(b.bg, b.text, dark ? 0.14 : 0.1);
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
    muted: ensure(mix(b.text, b.bg, 0.32), readable, b.text, 4.5),
    faint: ensure(mix(b.text, b.bg, 0.5), readable, b.text, 4.5),
    border,
    'border-strong': mix(b.bg, b.text, dark ? 0.22 : 0.18),
    brand: b.brand,
    'brand-hover': mix(b.brand, dark ? '#ffffff' : '#000000', 0.12),
    'brand-ink': brandInk,
    'brand-soft': brandSoft,
    'brand-text': ensure(b.brand, [b.bg, b.surface, brandSoft], b.text, 4.5),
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
    'glow-1': rgba(b.brand, dark ? 0.14 : 0.14),
    'glow-2': rgba(b.highlight, dark ? 0.1 : 0.16),
    'glow-3': rgba(b.brand, 0.07),
    'glow-band-1': rgba(b.brand, 0.35),
    'glow-band-2': rgba(b.highlight, 0.18),
  };
}

const block = (t: Record<string, string>) => Object.entries(t).map(([k, v]) => `--${k}:${v};`).join('');

/** The three-state theme blocks (light by default, dark by OS setting or data-theme toggle). */
export function paletteCss(name: PaletteName = ACTIVE_PALETTE): string {
  const p = PALETTES[name];
  const light = block(tokens(p.light, 'light'));
  const dark = block(tokens(p.dark, 'dark')) + 'color-scheme:dark;';
  return `:root{${light}}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){${dark}}}
:root[data-theme="dark"]{${dark}}`;
}

/** Brand colour as a plain hex, for places CSS variables can't reach (the logo SVG and favicon). */
export const brandHex = (name: PaletteName = ACTIVE_PALETTE) => PALETTES[name].light.brand;
export const highlightHex = (name: PaletteName = ACTIVE_PALETTE) => PALETTES[name].light.highlight;
