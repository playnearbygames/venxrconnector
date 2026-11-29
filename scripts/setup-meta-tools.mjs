// One-time setup for the Meta tools (meta_tools/, Python 3.11+):
// creates .venv-meta-mcp next to this project and installs meta_tools/requirements.txt into it.
import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const venv = path.join(root, '.venv-meta-mcp');
const win = process.platform === 'win32';
const venvPython = path.join(venv, win ? 'Scripts/python.exe' : 'bin/python');

const run = (cmd, args) => {
  console.log(`> ${cmd} ${args.join(' ')}`);
  const r = spawnSync(cmd, args, { stdio: 'inherit', cwd: root });
  return r.status === 0;
};

if (!existsSync(venvPython)) {
  // Prefer Python 3.11 (what the tools are built on), then whatever is installed.
  const candidates = win ? [['py', ['-3.11']], ['py', ['-3']], ['python', []]] : [['python3.11', []], ['python3', []]];
  if (!candidates.some(([cmd, pre]) => run(cmd, [...pre, '-m', 'venv', venv]))) {
    console.error('Could not create a Python virtual environment. Install Python 3.11+ and try again.');
    process.exit(1);
  }
}
if (!run(venvPython, ['-m', 'pip', 'install', '--disable-pip-version-check', '-q', '-r', path.join(root, 'meta_tools', 'requirements.txt')])) process.exit(1);
console.log('Meta tools ready. Start the app with: npm run dev');
