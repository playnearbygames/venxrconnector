/**
 * COLOURS: the only place to change the site's colours.
 *
 *  1. Pick a preset: set VITE_PALETTE=forest in .env (default "graphite").
 *  2. Or make your own: edit the `custom` entry and set VITE_PALETTE=custom.
 *
 *  Each palette needs five colours per mode:
 *    bg         page background
 *    surface    cards, inputs, windows
 *    text       main text colour
 *    brand      buttons, links, active states, the logo
 *    highlight  the emphasised words in headlines
 *
 *  Everything else (secondary text, borders, hover states, tints, glows, button text colour) is derived in
 *  tokens.ts, and secondary text, links and button labels are adjusted until they meet WCAG AA (4.5:1).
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
  /** Your own palette: replace these ten values and set VITE_PALETTE=custom. */
  custom: {
    label: 'Custom',
    description: 'Edit this one.',
    light: { bg: '#faf9f5', surface: '#ffffff', text: '#141413', brand: '#a94f2c', highlight: '#c6613f' },
    dark: { bg: '#262624', surface: '#30302e', text: '#faf9f5', brand: '#d97757', highlight: '#e08a6a' },
  },
} satisfies Record<string, Palette>;

export type PaletteName = keyof typeof PALETTES;

export const DEFAULT_PALETTE: PaletteName = 'graphite';

export const isPalette = (v: unknown): v is PaletteName => typeof v === 'string' && v in PALETTES;

export const resolvePalette = (v: unknown): PaletteName => (isPalette(v) ? v : DEFAULT_PALETTE);
