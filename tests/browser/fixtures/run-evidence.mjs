import { writeFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const reporter = fileURLToPath(new URL('./run-receipt.mjs', import.meta.url));
const runner = fileURLToPath(new URL('../../../scripts/run_evidence.py', import.meta.url));
const python = process.env.BROWSER_PYTHON || 'python3';
const root = fileURLToPath(new URL('../../../', import.meta.url));
export const browserPublication = path.join(root, '.test-stand/browser-public');

function run(...args) {
  return execFileSync(python, ['-B', runner, ...args], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim();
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

export function privateStandPath(info, target) {
  const resolved = evidencePath(target);
  const reserved = [browserPublication, info.project.outputDir].map(folder => path.resolve(folder));
  if (reserved.some(folder => resolved === folder || resolved.startsWith(folder + path.sep))) {
    throw new Error('Каталог стенда должен находиться вне вывода Playwright и публикации CI.');
  }
  return resolved;
}

export function browserStand(info, task, requested) {
  const parent = requested || '.test-stand/browser-stands';
  privateStandPath(info, `${parent}/${task}`);
  return run('child', task, parent);
}

function checkOverrides() {
  const argv = process.argv.slice(2);
  for (const [index, arg] of argv.entries()) {
    const [option, inline] = arg.split('=', 2);
    if (['--output', '--last-failed-file', '--update-snapshots', '--update-source-method'].includes(option)
        || arg.startsWith('-u')) {
      throw new Error(`Playwright ${option} запрещён. Используйте P4K_EVIDENCE_ROOT.`);
    }
    if (['--reporter', '--add-reporter'].includes(option)
        && (process.env.GITHUB_ACTIONS === 'true'
            || !(inline ?? argv[index + 1] ?? '').split(',').every(name => ['line', 'list', 'dot'].includes(name)))) {
      throw new Error(process.env.GITHUB_ACTIONS === 'true'
        ? `Playwright ${option} запрещён в CI.`
        : `Playwright ${option} поддерживает только line, list и dot.`);
    }
  }
  for (const [name, value] of Object.entries(process.env)) {
    if (value && (/^PLAYWRIGHT_(?:HTML_REPORT|LAST_RUN_OUTPUT_FILE)$/.test(name)
        || /^PLAYWRIGHT_(?:HTML|JSON|JUNIT|BLOB)_OUTPUT_(?:DIR|FILE|NAME)$/.test(name))) {
      throw new Error(`Переопределение ${name} запрещено. Используйте P4K_EVIDENCE_ROOT.`);
    }
  }
}

export function browserOutput(parent) {
  // CLI overrides are applied after config import, before the runner clears output.
  checkOverrides();
  if (process.env.GITHUB_ACTIONS === 'true') {
    const publication = evidencePath(browserPublication);
    const reporters = [[reporter, { publication }]];
    if (process.env.P4K_S01_ADM_DIAGNOSTIC === '1') {
      reporters.push([fileURLToPath(new URL('./s01-adm-diagnostic-reporter.mjs', import.meta.url)), { publication }]);
    }
    return {
      updateSnapshots: 'none',
      outputDir: evidencePath('.test-stand/browser-output'),
      reporter: reporters,
    };
  }
  // Playwright evaluates the config again in workers. Reuse the parent run.
  const workerRun = process.env.TEST_WORKER_INDEX !== undefined && process.env.P4K_PLAYWRIGHT_WORKER_RUN;
  const runDir = workerRun ? evidencePath(workerRun)
    : parent ? run('child', 'playwright', parent) : evidenceDirectory('playwright');
  process.env.P4K_PLAYWRIGHT_WORKER_RUN = runDir;
  return {
    updateSnapshots: 'none',
    outputDir: path.join(runDir, 'browser-output'),
    reporter: [['list'], ['json', { outputFile: path.join(runDir, 'browser-results.json') }], [reporter]],
  };
}
