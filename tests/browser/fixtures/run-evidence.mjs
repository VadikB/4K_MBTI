import { randomUUID } from 'node:crypto';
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
  return evidenceDirectory(task, requested || path.join(info.project.outputDir, `${task}-${randomUUID()}`));
}

export function evidencePath(target) {
  return run('check', target);
}

export function browserOutput() {
  if (process.env.GITHUB_ACTIONS === 'true') {
    return {
      outputDir: evidencePath('.test-stand/browser-output'),
      reporter: [['list'], ['json', { outputFile: evidencePath('.test-stand/browser-results.json') }], [reporter]],
    };
  }
  // Playwright evaluates the config again in workers. Reuse the parent run.
  const runDir = process.env.P4K_PLAYWRIGHT_WORKER_RUN
    ? evidencePath(process.env.P4K_PLAYWRIGHT_WORKER_RUN) : evidenceDirectory('playwright');
  process.env.P4K_PLAYWRIGHT_WORKER_RUN = runDir;
  return {
    outputDir: path.join(runDir, 'browser-output'),
    reporter: [['list'], ['json', { outputFile: path.join(runDir, 'browser-results.json') }], [reporter]],
  };
}
