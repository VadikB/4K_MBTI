import { writeFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const reporter = fileURLToPath(new URL('./run-receipt.mjs', import.meta.url));
const runner = fileURLToPath(new URL('../../../scripts/run_evidence.py', import.meta.url));
const python = process.env.BROWSER_PYTHON || 'python3';

function run(...args) {
  return execFileSync(python, ['-B', runner, ...args], { encoding: 'utf8' }).trim();
}

export function evidenceDirectory(task, requested) {
  return run('new', task, ...(requested ? [requested] : []));
}

export function browserEvidence(info, task, requested) {
  return run('child', task, requested || info.outputDir);
}

export function evidencePath(target) {
  return run('check', target);
}

export function isolatedLog(info, requested) {
  if (!requested) return undefined;
  const name = path.basename(evidencePath(requested));
  return evidencePath(path.join(browserEvidence(info, 'resource-log'), name));
}

export function writeProgress(directory, requested, key) {
  if (!requested) return;
  const name = path.basename(evidencePath(requested));
  writeFileSync(evidencePath(path.join(directory, name)), JSON.stringify({ progress_key: key }));
}

export function browserOutput(parent) {
  // The runner applies CLI overrides after importing the config and cleans outputDir
  // before the reporter starts. Reject overrides at config load time.
  if (process.argv.slice(2).some(arg => arg === '--output' || arg.startsWith('--output='))) {
    throw new Error('Playwright --output запрещён. Используйте P4K_EVIDENCE_ROOT.');
  }
  if (process.env.GITHUB_ACTIONS === 'true') {
    return {
      outputDir: evidencePath('.test-stand/browser-output'),
      reporter: [['list'], ['json', { outputFile: evidencePath('.test-stand/browser-results.json') }], [reporter]],
    };
  }
  // Playwright evaluates the config again in workers. Reuse the parent run.
  const workerRun = process.env.TEST_WORKER_INDEX !== undefined && process.env.P4K_PLAYWRIGHT_WORKER_RUN;
  const runDir = workerRun ? evidencePath(workerRun)
    : parent ? run('child', 'playwright', parent) : evidenceDirectory('playwright');
  process.env.P4K_PLAYWRIGHT_WORKER_RUN = runDir;
  return {
    outputDir: path.join(runDir, 'browser-output'),
    reporter: [['list'], ['json', { outputFile: path.join(runDir, 'browser-results.json') }], [reporter]],
  };
}
