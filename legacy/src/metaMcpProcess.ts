import { type ChildProcess, spawn, spawnSync } from 'node:child_process';
import { existsSync, mkdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { config, googleToolkitEnabled, metaToolkitEnabled } from './config.js';
import { type HelperPlatform, upstreamReachable } from './mcp/metaUpstream.js';

/**
 * Starts the Python tool helpers as private processes on 127.0.0.1, so `npm run dev` / `npm start` run
 * everything:
 *   meta_tools/server.py   → :8811
 *   google_tools/server.py → :8812
 * Python comes from .venv-meta-mcp (created by `npm run setup:meta-tools`), falling back to python3.
 * A helper that crashes is restarted with backoff, so one bad request can't take a platform down for good.
 */

interface Spec {
  platform: HelperPlatform;
  dir: string;
  port: number;
  env: Record<string, string>;
  enabled: () => boolean;
}

const specs: Spec[] = [
  {
    platform: 'meta',
    dir: config.metaTools.dir,
    port: config.metaTools.port,
    env: { META_TOOLS_HOST: '127.0.0.1', META_TOOLS_PORT: String(config.metaTools.port) },
    enabled: metaToolkitEnabled,
  },
  {
    platform: 'google',
    dir: config.googleTools.dir,
    port: config.googleTools.port,
    // Same OAuth client as the Node side, so the helper can refresh the tokens our Google login issued.
    env: {
      GOOGLE_TOOLS_HOST: '127.0.0.1',
      GOOGLE_TOOLS_PORT: String(config.googleTools.port),
      GOOGLE_CLIENT_ID: config.google.clientId,
      GOOGLE_CLIENT_SECRET: config.google.clientSecret,
    },
    enabled: () => config.enableGoogle && googleToolkitEnabled(),
  },
];

const children = new Map<HelperPlatform, ChildProcess>();
const restarts = new Map<HelperPlatform, number>();
let stopping = false;

function pythonPath(): string {
  const venv = path.resolve(config.metaTools.dir, '..', '.venv-meta-mcp', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
  if (existsSync(venv)) return venv;
  return process.platform === 'win32' ? 'python' : 'python3';
}

function spawnHelper(spec: Spec) {
  const tag = `[${spec.platform}-tools]`;
  const imageDir = path.join(tmpdir(), `venxr_${spec.platform}_images`);
  mkdirSync(imageDir, { recursive: true });
  const python = pythonPath();
  const child = spawn(python, ['-B', 'server.py'], {
    cwd: spec.dir,
    env: {
      ...process.env,
      ...spec.env,
      ALLOWED_IMAGE_DIR: imageDir,
      PYTHONUNBUFFERED: '1',
      PYTHONIOENCODING: 'utf-8',
      COLUMNS: '160',
    },
    stdio: ['ignore', 'pipe', 'pipe'],
    windowsHide: true,
  });
  children.set(spec.platform, child);
  console.log(`${tag} starting on port ${spec.port} (pid ${child.pid})`);

  const relay = (buf: Buffer) => {
    for (const line of buf.toString().split(/\r?\n/)) if (line.trim()) console.log(`${tag} ${line}`);
  };
  child.stdout?.on('data', relay);
  child.stderr?.on('data', relay);
  child.on('error', (err) => console.error(`${tag} could not start ${python}: ${err.message}. Run "npm run setup:meta-tools" first.`));
  child.on('exit', (code, signal) => {
    if (children.get(spec.platform) === child) children.delete(spec.platform);
    if (stopping) return;
    const n = (restarts.get(spec.platform) ?? 0) + 1;
    restarts.set(spec.platform, n);
    const delay = Math.min(60_000, 1000 * 2 ** Math.min(n, 6));
    console.error(`${tag} exited (${signal ?? `code ${code}`}); restarting in ${Math.round(delay / 1000)}s`);
    setTimeout(() => !stopping && spawnHelper(spec), delay).unref();
  });
  // A helper that stays up for 5 minutes resets its backoff.
  setTimeout(() => children.get(spec.platform) === child && restarts.set(spec.platform, 0), 5 * 60_000).unref();
}

export async function startToolHelpers(): Promise<void> {
  for (const spec of specs) {
    if (!spec.enabled()) continue;
    if (await upstreamReachable(spec.platform)) {
      console.log(`[${spec.platform}-tools] already running on port ${spec.port}, using it`);
      continue;
    }
    spawnHelper(spec);
  }
  process.on('exit', stopToolHelpers);
}

export function stopToolHelpers(): void {
  stopping = true;
  for (const [platform, c] of children) {
    children.delete(platform);
    if (!c.pid) continue;
    // On Windows the venv python.exe is a launcher with the real interpreter as its child: kill the tree.
    if (process.platform === 'win32') spawnSync('taskkill', ['/pid', String(c.pid), '/T', '/F'], { stdio: 'ignore' });
    else c.kill('SIGTERM');
  }
}
