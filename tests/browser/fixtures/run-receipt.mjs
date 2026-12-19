import { execFileSync, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, unlinkSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { browserPublication, evidencePath } from './run-evidence.mjs';

const root = fileURLToPath(new URL('../../../', import.meta.url)).replace(/\/$/, '');
const statuses = ['passed', 'failed', 'timedOut', 'skipped', 'interrupted'];
const publishedFiles = ['run-status.json', 'browser-results.json', 'run-receipt.json'];
const git = (...args) => execFileSync('git', args, { cwd: root, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });

function workflowAttempt() {
  const value = Number(process.env.GITHUB_RUN_ATTEMPT);
  return Number.isSafeInteger(value) && value > 0 ? value : 1;
}

function sourceIndex() {
  const files = git('ls-tree', '-r', '--name-only', '-z', 'HEAD', '--', 'tests', 'scripts', 'web/js', 'playwright.config.mjs');
  return new Set(files.split('\0').filter(file => /^[a-z0-9._/-]+\.(?:[cm]?js|ts|py)$/i.test(file)));
}

function safeLocation(sources, location) {
  if (!location || !Number.isSafeInteger(location.line) || location.line < 1) return null;
  try {
    const absolute = location.file.startsWith('file:') ? fileURLToPath(location.file) : path.resolve(root, location.file);
    const file = path.relative(root, absolute).split(path.sep).join('/');
    if (!sources.has(file)) return null;
    return { file, line: location.line };
  } catch {
    return null;
  }
}

function errorLocation(sources, error) {
  const direct = safeLocation(sources, error?.location);
  if (direct) return direct;
  for (const frame of error?.stack?.split('\n') ?? []) {
    const match = frame.match(/^\s+at (?:[^()\r\n]+ \()?((?:file:\/\/\/|\/|[A-Za-z]:[\\/])[^()\r\n]+):(\d+):\d+\)?$/);
    const location = match && safeLocation(sources, { file: match[1], line: Number(match[2]) });
    if (location) return location;
  }
  return null;
}

function sourceTitle(location) {
  if (!location) return null;
  const source = git('show', `HEAD:${location.file}`).split('\n').slice(location.line - 1, location.line + 1).join('\n');
  const start = source.match(/\btest(?:\.(?:skip|fixme|only|fail))?\s*\(\s*(['"`])/);
  if (!start) return null;
  const quote = start[1];
  const rest = source.slice(start.index + start[0].length);
  const end = quote === '`' ? rest.search(/`|\$\{/) : rest.indexOf(quote);
  if (end < 0) return null;
  const title = rest.slice(0, end).trim();
  if (!/^[\p{L}\p{M}\p{N}\p{Zs} .,:;_+/?=()\[\]→—–-]{1,140}$/u.test(title)
      || /:\/\/|\b(?:bearer|authorization|cookie|password|secret|token|api[-_ ]key)\s*[:=]|[a-z0-9_-]{32,}/i.test(title)) return null;
  return quote === '`' && rest.startsWith('${', end) ? `${title} […]` : title;
}

function failingStep(steps, error, phase = 'test') {
  for (const step of [...steps].reverse()) {
    const currentPhase = step.category === 'hook'
      ? ({ 'Before Hooks': 'setup', 'After Hooks': 'teardown', 'Worker Cleanup': 'teardown' })[step.title] ?? phase
      : phase;
    const nested = failingStep(step.steps, error, currentPhase);
    if (nested) return nested;
    if (step.error && (step.error === error || (error.stack && step.error.stack === error.stack)
        || (error.message && step.error.message === error.message))) return { step, phase: currentPhase };
  }
  return null;
}

function describeError(sources, error, status, step) {
  const category = status === 'timedOut' || /^Timed out waiting /.test(error.message ?? '') ? 'timeout'
    : status === 'interrupted' ? 'interrupted'
    : step?.category === 'expect' ? 'assertion'
    : step?.category === 'pw:api' ? 'browser-api'
    : error.value !== undefined ? 'thrown-value' : 'exception';
  const message = error.message ?? '';
  // Fixed codes only. No substring, matcher parameter or actual value is copied.
  const reason = /Executable doesn't exist/.test(message) ? 'browser-executable-missing'
    : /\bECONNREFUSED\b/.test(message) ? 'connection-refused'
    : /Target page, context or browser has been closed/.test(message) ? 'browser-target-closed'
    : category === 'assertion' ? 'expectation-not-met'
    : category === 'timeout' ? 'deadline-exceeded' : null;
  return { category, location: errorLocation(sources, error) ?? safeLocation(sources, step?.location), reason };
}

const admWaits = new Set([
  'stand-ready', 'document-fonts', 'manual-add-response', 'filechooser', 'download', 'download-path',
  'import-response', 'invalid-import-response', 'legacy-import-response', 'mixed-import-response',
  'parallel-route-fetch', 'parallel-route-held', 'parallel-immediate-response', 'parallel-delayed-response',
  'invitation-refusal-response', 'batch-invitation-response', 'batch-assignment-response', 'stand-shutdown',
]);

const admPhases = new Set([
  'stand-setup-started', 'scenario-started', 'member-form-verified', 'csv-import-verified',
  'parallel-updates-verified', 'invalid-invitation-verified', 'appeal-navigation-verified',
  'scenario-finished', 'scenario-threw',
  'server-stop-started', 'server-stop-escalated', 'server-stop-finished',
  'database-cleanup-started', 'database-cleanup-finished',
]);

function admTiming(result, location) {
  if (location?.file !== 'tests/browser/adm-vis-03.spec.mjs') return null;
  const phases = {};
  let lastCompletedWait = null;
  for (const { type, description } of result.annotations || []) {
    if (typeof description !== 'string') continue;
    if (type === 'adm-vis-03-phase') {
      const match = /^([a-z-]+):(\d{1,7})$/.exec(description);
      if (match && admPhases.has(match[1])) phases[match[1]] = Number(match[2]);
    }
    if (type === 'adm-vis-03-await') {
      const match = /^([a-z-]+):end$/.exec(description);
      if (match && admWaits.has(match[1]) && match[1] !== 'stand-shutdown') lastCompletedWait = match[1];
    }
  }
  return { status: result.status, last_completed_wait: lastCompletedWait, phases_ms: phases };
}

function unfinishedAdmWaits(result, location) {
  if (result.status !== 'timedOut' || location?.file !== 'tests/browser/adm-vis-03.spec.mjs') return [];
  const pending = new Set();
  for (const { type, description } of result.annotations || []) {
    if (type !== 'adm-vis-03-await' || typeof description !== 'string') continue;
    const [operation, phase, extra] = description.split(':');
    if (extra !== undefined || !admWaits.has(operation)) continue;
    if (phase === 'start') pending.add(operation);
    if (phase === 'end') pending.delete(operation);
  }
  return [...pending];
}

export default class RunReceipt {
  constructor(options = {}) {
    this.publication = options.publication;
    this.attempts = Object.fromEntries(statuses.map(status => [status, 0]));
    this.failures = [];
    this.runErrors = [];
    this.admTimings = [];
    this.count = 0;
    this.started = performance.now();
    this.sources = this.publication ? sourceIndex() : new Set();
  }

  printsToStdio() {
    // CI uses only this reporter. Prevent Playwright from adding its raw fallback reporter.
    return Boolean(this.publication);
  }

  onBegin(config, suite) {
    this.setup = config.globalSetup;
    this.teardown = config.globalTeardown;
    this.output = evidencePath(this.publication || config.projects[0].outputDir);
    this.count = suite.allTests().length;
  }

  onTestBegin() {
    this.testsStarted = true;
  }

  onTestEnd(test, result) {
    if (Object.hasOwn(this.attempts, result.status)) this.attempts[result.status] += 1;
    if (!this.publication || !statuses.includes(result.status) || result.status === 'skipped') return;
    const location = safeLocation(this.sources, test.location);
    const timing = admTiming(result, location);
    if (timing) this.admTimings.push(timing);
    if (result.status === test.expectedStatus) return;
    // Playwright's opaque ID is stable across retries and distinguishes parameterized titles.
    const id = /^[\da-f]{20}-[\da-f]{20}$/.test(test.id) ? test.id : null;
    const errors = result.errors.length ? result.errors.map(error => {
      const match = failingStep(result.steps, error);
      return { phase: match?.phase ?? 'test', ...describeError(this.sources, error, result.status, match?.step) };
    }) : [{ phase: 'test', category: result.status === 'passed' ? 'unexpected-pass' : 'missing-error',
      location: null, reason: null }];
    const pending = unfinishedAdmWaits(result, location);
    this.failures.push({
      location, id, title: sourceTitle(location), status: result.status,
      duration_ms: Math.max(0, Math.round(result.duration)), attempt: result.retry + 1, errors,
      ...(pending.length ? { pending_operations: pending } : {}),
    });
  }

  onError(error) {
    if (!this.publication) return;
    const location = errorLocation(this.sources, error);
    const matches = file => file && location && safeLocation(this.sources, { file, line: 1 })?.file === location.file;
    const timer = error.message?.match(/^(?:\x1b\[\d+m)*Timed out waiting [\d.]+s for the (global setup|global teardown|teardown for global setup)\b/);
    const cleanup = /\n\s+at Object\.teardown(?: \[as setup\])? \([^\n]*\/playwright\/lib\/runner\/index\.js:\d+:\d+\)/.test(error.stack ?? '');
    const phase = matches(this.teardown) || cleanup || timer?.[1]?.includes('teardown')
      || (matches(this.setup) && this.testsStarted) ? 'teardown'
      : matches(this.setup) || timer?.[1] === 'global setup' ? 'setup' : 'run';
    this.runErrors.push({
      phase, status: 'failed', attempt: workflowAttempt(), elapsed_ms: Math.round(performance.now() - this.started),
      ...describeError(this.sources, error, 'failed'),
    });
  }

  onEnd(result) {
    const output = evidencePath(this.output || this.publication);
    mkdirSync(output, { recursive: true });
    const status = `${JSON.stringify({ tests: this.count, status: result.status })}\n`;
    const files = [{ path: 'run-status.json', sha256: createHash('sha256').update(status).digest('hex') }];
    writeFileSync(evidencePath(path.join(output, 'run-status.json')), status, { flag: 'wx' });
    if (this.publication) {
      const report = `${JSON.stringify({ tests: this.count, status: result.status, attempts: this.attempts,
        failures: this.failures, run_errors: this.runErrors,
        ...(this.admTimings.length ? { adm_vis_03_timing: this.admTimings } : {}) })}\n`;
      writeFileSync(evidencePath(path.join(output, 'browser-results.json')), report, { flag: 'wx' });
      files.push({ path: 'browser-results.json', sha256: createHash('sha256').update(report).digest('hex') });
    }
    const mode = ['fast', 'runtime'].includes(process.env.BROWSER_SUITE) ? process.env.BROWSER_SUITE : 'local';
    const metadata = { task: 'browser', commit: git('rev-parse', 'HEAD').trim(), mode,
      outcome: result.status === 'passed' ? 'PASS' : 'FAIL', files };
    writeFileSync(evidencePath(path.join(output, 'run-receipt.json')), `${JSON.stringify(metadata, null, 2)}\n`, { flag: 'wx' });
  }
}

function runCI(args) {
  const suite = process.env.BROWSER_SUITE;
  if (!(suite === 'fast' && args.length === 0)
      && !(suite === 'runtime' && args.length === 1 && /^--shard=[1-4]\/4$/.test(args[0]))) {
    throw new Error('Invalid browser lane');
  }
  const output = evidencePath(browserPublication);
  const exists = name => existsSync(evidencePath(path.join(output, name)));
  if (publishedFiles.some(exists)) throw new Error('Browser publication already exists');
  const started = performance.now();
  // Config/module loading can fail before Playwright installs its reporter.
  // Never send child output directly to the CI console, including launcher failures.
  const result = spawnSync('xvfb-run', ['-a', process.execPath, 'node_modules/@playwright/test/cli.js',
    'test', '--config', 'tests/browser/playwright.ci.config.mjs',
    ...(suite === 'runtime' ? ['--fully-parallel', ...args] : [])], { cwd: root, stdio: 'ignore' });
  const complete = publishedFiles.every(exists);
  const reported = complete ? JSON.parse(readFileSync(evidencePath(path.join(output, 'run-status.json')), 'utf8')).status : null;
  if (!complete || ((reported === 'passed') !== (result.status === 0))) {
    // These exact files were absent at launch. Discard partial or contradictory receipts.
    for (const name of publishedFiles.filter(exists)) unlinkSync(evidencePath(path.join(output, name)));
    const receipt = new RunReceipt({ publication: output });
    receipt.runErrors.push({ phase: 'startup', status: 'failed', attempt: workflowAttempt(), elapsed_ms: Math.round(performance.now() - started),
      location: null, category: 'launcher',
      reason: result.error?.code === 'ENOENT' ? 'launcher-missing' : result.signal ? 'launcher-interrupted' : 'report-unavailable' });
    receipt.onEnd({ status: 'failed' });
    console.error('Browser run could not produce its report. See the compact CI evidence.');
    return 1;
  }
  return result.status === 0 ? 0 : 1;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    process.exitCode = runCI(process.argv.slice(2));
  } catch {
    console.error('Browser CI launcher could not write protected evidence.');
    process.exitCode = 1;
  }
}
