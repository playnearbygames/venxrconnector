import { type ChildProcess, spawn, spawnSync } from 'node:child_process';
import { existsSync, mkdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { config, metaToolkitEnabled } from './config.js';
import { upstreamReachable } from './mcp/metaUpstream.js';

/**
 * Starts the Meta tools (meta_tools/server.py) as a helper process on 127.0.0.1:<port>, so
 * `npm run dev` / `npm start` run everything. Python comes from .venv-meta-mcp (created by
 * `npm run setup:meta-tools`), falling back to `python3` / `python` on the PATH.
 */
let child: ChildProcess | null = null;

function pythonPath(): string {
  const venv = path.resolve(config.metaTools.dir, '..', '.venv-meta-mcp', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
  if (existsSync(venv)) return venv;
  return process.platform === 'win32' ? 'python' : 'python3';
}

export async function startMetaTools(): Promise<void> {
  if (!metaToolkitEnabled()) return;
  if (await upstreamReachable()) {
    console.log(`[meta-tools] already running on port ${config.metaTools.port}, using it`);
    return;
  }

  const imageDir = path.join(tmpdir(), 'venxr_ad_images');
  mkdirSync(imageDir, { recursive: true });
  const python = pythonPath();
  child = spawn(python, ['-B', 'server.py'], {
    cwd: config.metaTools.dir,
    env: {
      ...process.env,
      META_TOOLS_HOST: '127.0.0.1',
      META_TOOLS_PORT: String(config.metaTools.port),
      ALLOWED_IMAGE_DIR: imageDir,
      PYTHONUNBUFFERED: '1',
      PYTHONIOENCODING: 'utf-8',
      COLUMNS: '160',
    },
    stdio: ['ignore', 'pipe', 'pipe'],
    windowsHide: true,
  });
  console.log(`[meta-tools] starting on port ${config.metaTools.port} (pid ${child.pid})`);

  const relay = (buf: Buffer) => {
    for (const line of buf.toString().split(/\r?\n/)) if (line.trim()) console.log(`[meta-tools] ${line}`);
  };
  child.stdout?.on('data', relay);
  child.stderr?.on('data', relay);
  child.on('error', (err) =>
    console.error(`[meta-tools] could not start ${python}: ${err.message}. Run "npm run setup:meta-tools" first.`),
  );
  child.on('exit', (code, signal) => {
    if (child) console.error(`[meta-tools] exited (${signal ?? `code ${code}`}). Falling back to the built-in meta_get_campaigns.`);
    child = null;
  });

  process.on('exit', stopMetaTools);
}

export function stopMetaTools(): void {
  const c = child;
  if (!c?.pid) return;
  child = null;
  // On Windows the venv python.exe is a launcher with the real interpreter as its child: kill the tree.
  if (process.platform === 'win32') spawnSync('taskkill', ['/pid', String(c.pid), '/T', '/F'], { stdio: 'ignore' });
  else c.kill('SIGTERM');
}
