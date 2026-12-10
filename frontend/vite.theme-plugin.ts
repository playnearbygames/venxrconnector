import type { Plugin } from 'vite';
import { PALETTES, resolvePalette } from './src/theme/palettes.ts';
import { paletteCss } from './src/theme/tokens.ts';
import { logoSvgDocument } from './src/theme/logo.ts';

const VIRTUAL_ID = 'virtual:theme.css';
const RESOLVED_ID = '\0' + VIRTUAL_ID;

/**
 * Writes the colour tokens for the chosen palette as plain CSS at build time (`import 'virtual:theme.css'`),
 * and serves/emits a favicon in the palette's brand colour. No inline <style> or <script> is needed.
 */
export function themePlugin(paletteEnv: string | undefined): Plugin {
  const palette = resolvePalette(paletteEnv);
  const favicon = logoSvgDocument(PALETTES[palette].light.brand);
  return {
    name: 'venxr-theme',
    resolveId(id) {
      return id === VIRTUAL_ID ? RESOLVED_ID : undefined;
    },
    load(id) {
      return id === RESOLVED_ID ? `/* palette: ${palette} */\n${paletteCss(palette)}` : undefined;
    },
    configureServer(server) {
      server.middlewares.use('/favicon.svg', (_req, res) => {
        res.setHeader('Content-Type', 'image/svg+xml');
        res.end(favicon);
      });
    },
    generateBundle(options) {
      // Only the client build ships the favicon.
      if (options.dir?.endsWith('dist-ssr')) return;
      this.emitFile({ type: 'asset', fileName: 'favicon.svg', source: favicon });
    },
  };
}
