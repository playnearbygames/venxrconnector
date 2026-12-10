// Writes static HTML for the public pages into dist/ (dist/<page>/index.html), so search engines and the first
// paint see real content. Runs after `vite build` and `vite build --ssr src/entry-server.tsx --outDir dist-ssr`.
// The browser then renders the app fresh (main.tsx uses createRoot), so the markup only has to look right.
import { mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const dist = join(root, 'dist');
const ssrDir = join(root, 'dist-ssr');

const escape = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

const { render, PRERENDER_PATHS } = await import(pathToFileURL(join(ssrDir, 'entry-server.js')).href);
const shell = await readFile(join(dist, 'index.html'), 'utf8');
if (!shell.includes('<!--app-html-->')) throw new Error('dist/index.html has no <!--app-html--> placeholder');

for (const path of PRERENDER_PATHS) {
  const { html, head } = await render(path);
  const tags = head
    ? `<title>${escape(head.title)}</title>\n    <meta name="description" content="${escape(head.description)}" />`
    : '';
  const page = shell.replace('<!--app-head-->', tags).replace('<!--app-html-->', html);
  const file = path === '/' ? join(dist, 'index.html') : join(dist, path.slice(1), 'index.html');
  await mkdir(dirname(file), { recursive: true });
  await writeFile(file, page);
  console.log(`prerendered ${path} (${Math.round(page.length / 1024)} kB)`);
}
await rm(ssrDir, { recursive: true, force: true });
