/**
 * Build the static PWA bundle.
 *
 * The export flag is set here rather than through a shell-specific env
 * prefix so the same command works on Windows, macOS and Linux.
 */

import { spawnSync } from 'node:child_process';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const webRoot = join(here, '..');

const nextBin = join(
  webRoot,
  'node_modules',
  'next',
  'dist',
  'bin',
  'next',
);

const result = spawnSync(process.execPath, [nextBin, 'build'], {
  cwd: webRoot,
  stdio: 'inherit',
  env: { ...process.env, NEXT_OUTPUT: 'export' },
});

process.exit(result.status ?? 1);
