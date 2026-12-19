import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { test } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { browserEvidence } from '../browser/fixtures/run-evidence.mjs';
import RunReceipt from '../browser/fixtures/run-receipt.mjs';

const root = fileURLToPath(new URL('../..', import.meta.url));

test('ADM-VIS-03 timeout evidence contains only known unfinished operations', () => {
  const receipt = new RunReceipt({ publication: path.join(root, '.test-stand/browser-public') });
  const type = 'adm-vis-03-await';
  const annotations = ['download:start', 'download:end', 'parallel-route-held:start',
    'parallel-route-fetch:start', 'private-value:start', 'filechooser:start:private-value']
    .map(description => ({ type, description }));
  receipt.onTestEnd({
    location: { file: path.join(root, 'tests/browser/adm-vis-03.spec.mjs'), line: 10 },
    expectedStatus: 'passed',
  }, {
    status: 'timedOut', duration: 150000, retry: 0, steps: [],
    errors: [{ message: 'private-value' }], annotations,
  });
  assert.deepEqual(receipt.failures[0].pending_operations, ['parallel-route-held', 'parallel-route-fetch']);
  assert.doesNotMatch(JSON.stringify(receipt.failures), /private-value/);
});

test('both CLI output overrides are rejected before cleanup', () => {
  const marker = path.join(root, 'docs/evc');
  for (const flags of [['--output', marker], [`--output=${marker}`]]) {
    // Listing collects the config but never runs Playwright's destructive cleanup.
    const result = spawnSync(process.execPath, [
      'node_modules/@playwright/test/cli.js', 'test', '--list', ...flags,
    ], { cwd: root, encoding: 'utf8' });
    assert.equal(result.status, 1, result.stdout);
    assert.match(result.stderr, /--output/);
  }
});

test('one requested parent accepts independent test and retry directories', () => {
  const stand = path.join(root, '.test-stand');
  fs.mkdirSync(stand, { recursive: true });
  const parent = fs.mkdtempSync(path.join(stand, 'isolation-'));
  try {
    const info = { outputDir: parent };
    const first = browserEvidence(info, 'replay', parent);
    const second = browserEvidence(info, 'replay', parent);
    assert.notEqual(first, second);
    assert.ok(first.startsWith(parent + path.sep));
    assert.ok(second.startsWith(parent + path.sep));
    assert.throws(() => browserEvidence(info, 'replay', path.join(root, 'docs/evc')));
  } finally {
    fs.rmSync(parent, { recursive: true });
  }
});

test('progress paths are checked and isolated', async () => {
  const { writeProgress } = await import('../browser/fixtures/run-evidence.mjs');
  const stand = path.join(root, '.test-stand');
  fs.mkdirSync(stand, { recursive: true });
  const dir = fs.mkdtempSync(path.join(stand, 'progress-'));
  try {
    const requested = path.join(stand, 'progress.json');
    writeProgress(dir, requested, 'synthetic');
    assert.deepEqual(JSON.parse(fs.readFileSync(path.join(dir, 'progress.json'))), { progress_key: 'synthetic' });
    assert.throws(() => writeProgress(dir, path.join(root, 'docs/evc/progress.json'), 'invalid'));
    const escaped = path.join(dir, 'escape');
    fs.symlinkSync(path.join(root, 'docs/evc'), escaped);
    assert.throws(() => writeProgress(dir, path.join(escaped, 'progress.json'), 'invalid'));
  } finally {
    fs.rmSync(dir, { recursive: true });
  }
});


test('real Playwright cleanup and retries stay in each run directory', async () => {
  const parent = path.join(root, '.test-stand');
  fs.mkdirSync(parent, { recursive: true });
  const dir = fs.mkdtempSync(path.join(parent, 'parallel-'));
  const config = path.join(dir, 'probe.config.mjs');
  const helper = pathToFileURL(path.join(root, 'tests/browser/fixtures/run-evidence.mjs')).href;
  const evidence = path.join(dir, 'outputs');
  fs.mkdirSync(evidence);
  // CI sets GITHUB_ACTIONS. The probe explicitly exercises local run allocation.
  const env = { ...process.env, GITHUB_ACTIONS: 'false' };
  fs.writeFileSync(config, `
    import { defineConfig } from '@playwright/test';
    import { browserOutput } from '${helper}';
    export default defineConfig({ ...browserOutput(${JSON.stringify(evidence)}), testDir: '.',
      testMatch: 'probe.spec.mjs', retries: 1, repeatEach: 2, workers: 2 });
  `);
  fs.writeFileSync(path.join(dir, 'probe.spec.mjs'), `
    import { test, expect } from '@playwright/test';
    import { writeFileSync } from 'node:fs';
    import { join } from 'node:path';
    import { browserEvidence } from '${helper}';
    test('controlled retry', ({}, info) => {
      const result = browserEvidence(info, 'probe', ${JSON.stringify(evidence)});
      writeFileSync(join(result, 'proof.json'), JSON.stringify({ retry: info.retry }), { flag: 'wx' });
      expect(info.retry).toBe(1);
    });
  `);
  const cli = ['node_modules/@playwright/test/cli.js', 'test', '-c', config];
  const run = () => new Promise((resolve, reject) => {
    const child = spawn(process.execPath, cli, { cwd: root, env });
    let log = '';
    child.stdout.on('data', data => { log += data; });
    child.stderr.on('data', data => { log += data; });
    child.once('error', reject);
    child.once('close', code => resolve({ code, log }));
  });
  const guard = path.join(dir, 'guard');
  fs.mkdirSync(guard);
  fs.writeFileSync(path.join(guard, 'keep'), 'sentinel');
  try {
    for (const flags of [['--output', guard], [`--output=${guard}`]]) {
      const rejected = spawnSync(process.execPath, [...cli, ...flags], { cwd: root, env, encoding: 'utf8' });
      assert.equal(rejected.status, 1, rejected.stdout);
      assert.match(rejected.stderr, /--output/);
      assert.equal(fs.readFileSync(path.join(guard, 'keep'), 'utf8'), 'sentinel');
    }
    const results = await Promise.all([run(), run()]);
    for (const result of results) assert.equal(result.code, 0, result.log);
    assert.equal(fs.readdirSync(path.join(evidence, 'playwright')).length, 2);
    const attempts = fs.readdirSync(path.join(evidence, 'probe'));
    assert.equal(attempts.length, 8);
    const attemptsByRetry = attempts.map(attempt => JSON.parse(fs.readFileSync(
      path.join(evidence, 'probe', attempt, 'proof.json'))).retry);
    assert.deepEqual(attemptsByRetry.sort(), [0, 0, 0, 0, 1, 1, 1, 1]);
  } finally {
    fs.rmSync(dir, { recursive: true });
  }
});

test('Playwright rejects report and last-run overrides before touching tracked sentinels', () => {
  const parent = path.join(root, '.test-stand');
  fs.mkdirSync(parent, { recursive: true });
  const dir = fs.mkdtempSync(path.join(parent, 'argv-fixture-'));
  const protectedDir = path.join(dir, 'tracked');
  const marker = path.join(protectedDir, 'keep.json');
  fs.mkdirSync(protectedDir);
  fs.writeFileSync(marker, '{"sentinel":true}\n');
  const git = (...args) => {
    const run = spawnSync('git', ['-C', dir, '-c', 'core.hooksPath=/dev/null', ...args], { encoding: 'utf8' });
    assert.equal(run.status, 0, run.stderr);
  };
  git('init', '-q');
  git('add', 'tracked/keep.json');
  git('-c', 'user.name=Test', '-c', 'user.email=test@example.test', 'commit', '-qm', 'sentinel');
  const helper = pathToFileURL(path.join(root, 'tests/browser/fixtures/run-evidence.mjs')).href;
  const config = path.join(dir, 'probe.config.mjs');
  fs.writeFileSync(config, `import { defineConfig } from '@playwright/test'; import { browserOutput } from '${helper}';
    export default defineConfig({ ...browserOutput(), testDir: '.', testMatch: 'probe.spec.mjs' });`);
  fs.writeFileSync(path.join(dir, 'probe.spec.mjs'), "import { test } from '@playwright/test'; test('sentinel', () => {});");
  const cli = ['node_modules/@playwright/test/cli.js', 'test', '-c', config];
  const probes = [
    ['PLAYWRIGHT_HTML_OUTPUT_DIR', protectedDir, ['--reporter=html']],
    ['PLAYWRIGHT_HTML_REPORT', protectedDir, ['--reporter=html']],
    ['PLAYWRIGHT_JSON_OUTPUT_FILE', marker, []],
    ['PLAYWRIGHT_JUNIT_OUTPUT_NAME', marker, ['--reporter=junit']],
    ['PLAYWRIGHT_BLOB_OUTPUT_FILE', marker, ['--reporter=blob']],
    ['PLAYWRIGHT_LAST_RUN_OUTPUT_FILE', marker, []],
    [null, null, ['--last-failed-file', marker]],
    [null, null, [`--last-failed-file=${marker}`]],
  ];
  try {
    const failures = [];
    for (const [name, value, flags] of probes) {
      const env = { ...process.env, GITHUB_ACTIONS: 'false' };
      if (name) env[name] = value;
      // Restore the control before each baseline probe.
      fs.mkdirSync(protectedDir, { recursive: true });
      fs.writeFileSync(marker, '{"sentinel":true}\n');
      const result = spawnSync(process.execPath, [...cli, ...flags], { cwd: root, env, encoding: 'utf8' });
      if (result.status !== 1 || !/Playwright|PLAYWRIGHT/.test(result.stderr)
          || !fs.existsSync(marker) || fs.readFileSync(marker, 'utf8') !== '{"sentinel":true}\n') {
        failures.push(name || flags[0]);
      }
    }
    assert.deepEqual(failures, []);
  } finally {
    fs.rmSync(dir, { recursive: true });
  }
});

test('CI publication excludes state and logs after create or destroy failures', () => {
  const parent = path.join(root, '.test-stand');
  fs.mkdirSync(parent, { recursive: true });
  const dir = fs.mkdtempSync(path.join(parent, 'ci-publication-'));
  const git = (...args) => {
    const run = spawnSync('git', ['-C', dir, ...args], { encoding: 'utf8' });
    assert.equal(run.status, 0, run.stderr);
  };
  try {
    git('init', '-q');
    fs.writeFileSync(path.join(dir, '.gitignore'), '.test-stand/\nnode_modules\n');
    git('add', '.gitignore');
    git('-c', 'user.name=Test', '-c', 'user.email=test@example.test', 'commit', '-qm', 'fixture');
    const helperDir = path.join(dir, 'tests/browser/fixtures');
    fs.mkdirSync(helperDir, { recursive: true });
    fs.mkdirSync(path.join(dir, 'scripts'));
    for (const name of ['run-evidence.mjs', 'run-receipt.mjs']) {
      fs.copyFileSync(path.join(root, 'tests/browser/fixtures', name), path.join(helperDir, name));
    }
    fs.copyFileSync(path.join(root, 'scripts/run_evidence.py'), path.join(dir, 'scripts/run_evidence.py'));
    fs.symlinkSync(path.join(root, 'node_modules'), path.join(dir, 'node_modules'));
    fs.writeFileSync(path.join(dir, 'playwright.config.mjs'), `
      import { defineConfig } from '@playwright/test'; import { browserOutput } from './tests/browser/fixtures/run-evidence.mjs';
      export default defineConfig({ ...browserOutput(), testDir: '.', testMatch: 'probe.spec.mjs', workers: 1 });
    `);
    fs.writeFileSync(path.join(dir, 'probe.spec.mjs'), `
      import { test } from '@playwright/test'; import { writeFileSync } from 'node:fs'; import path from 'node:path';
      import * as evidence from './tests/browser/fixtures/run-evidence.mjs';
      for (const stage of ['create', 'destroy']) test(stage, ({}, info) => {
        const stand = (evidence.browserStand || evidence.browserEvidence)(info, 'stand');
        writeFileSync(path.join(stand, 'state.json'), '{"password":"synthetic-secret"}');
        writeFileSync(path.join(stand, 'server.log'), 'postgres://synthetic-secret');
        writeFileSync(info.outputPath('untrusted.json'), '{"password":"synthetic-secret"}');
        throw new Error(stage + ' failure: synthetic-secret');
      });
    `);
    const env = { ...process.env, GITHUB_ACTIONS: 'true' };
    delete env.P4K_EVIDENCE_ROOT;
    const run = spawnSync(process.execPath, ['node_modules/@playwright/test/cli.js', 'test'], {
      cwd: dir, env, encoding: 'utf8',
    });
    assert.equal(run.status, 1, run.stdout);
    const workflow = fs.readFileSync(path.join(root, '.github/workflows/full-verification.yml'), 'utf8');
    const upload = workflow.split('name: full-verification-browser-')[1].split('if-no-files-found')[0];
    const published = upload.match(/^\s+\.test-stand\/.*$/gm).map(line => line.trim());
    for (const name of published) {
      const file = path.join(dir, name);
      const files = fs.statSync(file).isDirectory()
        ? fs.readdirSync(file, { recursive: true }).map(entry => path.join(file, entry))
          .filter(entry => fs.statSync(entry).isFile())
        : [file];
      for (const artifact of files) assert.doesNotMatch(fs.readFileSync(artifact, 'utf8'), /synthetic-secret/);
    }
    assert.equal(published.length, 3);
    assert.doesNotMatch(run.stdout + run.stderr, /synthetic-secret/);
    const results = JSON.parse(fs.readFileSync(path.join(dir, '.test-stand/browser-public/browser-results.json')));
    assert.equal(results.attempts.failed, 2);
    const privateRoot = path.join(dir, '.test-stand/browser-stands/stand');
    assert.equal(fs.readdirSync(privateRoot).length, 2);
    const status = JSON.parse(fs.readFileSync(path.join(dir, '.test-stand/browser-public/run-status.json')));
    assert.equal(status.status, 'failed');
  } finally {
    fs.rmSync(dir, { recursive: true });
  }
});

function receiptProbe(files, run) {
  const parent = path.join(root, '.test-stand');
  fs.mkdirSync(parent, { recursive: true });
  const dir = fs.mkdtempSync(path.join(parent, 'receipt-probe-'));
  const env = { ...process.env, GITHUB_ACTIONS: 'true', BROWSER_SUITE: 'fast', GITHUB_RUN_ATTEMPT: '3' };
  const helperDir = 'tests/browser/fixtures';
  const git = (...args) => {
    const result = spawnSync('git', ['-C', dir, '-c', 'core.hooksPath=/dev/null', ...args], { encoding: 'utf8' });
    assert.equal(result.status, 0, result.stderr);
  };
  const write = (name, data) => {
    fs.mkdirSync(path.dirname(path.join(dir, name)), { recursive: true });
    fs.writeFileSync(path.join(dir, name), data);
  };
  try {
    git('init', '-q');
    write('.gitignore', '.test-stand/\nnode_modules\n');
    for (const name of [`${helperDir}/run-evidence.mjs`, `${helperDir}/run-receipt.mjs`, 'scripts/run_evidence.py']) {
      write(name, fs.readFileSync(path.join(root, name)));
    }
    fs.symlinkSync(path.join(root, 'node_modules'), path.join(dir, 'node_modules'));
    for (const [name, data] of Object.entries(files)) write(name, data);
    git('add', '.');
    git('-c', 'user.name=Test', '-c', 'user.email=test@example.test', 'commit', '-qm', 'probe');
    run({ dir, env, write, helperDir });
  } finally {
    fs.rmSync(dir, { recursive: true });
  }
}

const probeConfig = extra => `
  import { defineConfig } from '@playwright/test';
  import { browserOutput } from './fixtures/run-evidence.mjs';
  export default defineConfig({ ...browserOutput(), testDir: '.', testMatch: 'probe.spec.mjs',
    workers: 1, ${extra} });
`;
const probeConfigName = 'tests/browser/playwright.ci.config.mjs';
const probeSpecName = 'tests/browser/probe.spec.mjs';
const runProbe = ({ dir, env }, args = []) => spawnSync(process.execPath, [
  'node_modules/@playwright/test/cli.js', 'test', '-c', probeConfigName, ...args,
], { cwd: dir, env, encoding: 'utf8' });

function launchProbe({ env, dir, write, helperDir }) {
  write('bin/xvfb-run', '#!/bin/sh\nshift\nexec "$@"\n');
  fs.chmodSync(path.join(dir, 'bin/xvfb-run'), 0o700);
  return spawnSync(process.execPath, [`${helperDir}/run-receipt.mjs`], {
    cwd: dir, env: { ...env, PATH: `${dir}/bin${path.delimiter}${env.PATH}` }, encoding: 'utf8',
  });
}

function publicReport({ dir }, result) {
  assert.equal(result.status, 1, result.stdout + result.stderr);
  assert.doesNotMatch(result.stdout + result.stderr, /CONTROL_SECRET/);
  const output = path.join(dir, '.test-stand/browser-public');
  assert.deepEqual(fs.readdirSync(output).sort(), ['browser-results.json', 'run-receipt.json', 'run-status.json']);
  const read = name => {
    const raw = fs.readFileSync(path.join(output, name), 'utf8');
    assert.doesNotMatch(raw, /CONTROL_SECRET|https:\/\/private\.invalid|\b(?:snippet|stack|stdout|stderr)\b/);
    return JSON.parse(raw);
  };
  assert.equal(read('run-status.json').status, 'failed');
  const receipt = read('run-receipt.json');
  assert.equal(receipt.outcome, 'FAIL');
  assert.deepEqual(receipt.files.map(file => file.path), ['run-status.json', 'browser-results.json']);
  for (const file of receipt.files) {
    assert.equal(file.sha256, createHash('sha256').update(fs.readFileSync(path.join(output, file.path))).digest('hex'));
  }
  return read('browser-results.json');
}

test('compact CI diagnostics identify unexpected tests, retries and hooks without raw values', () => {
  receiptProbe({
    [probeConfigName]: probeConfig('retries: 1'),
    [probeSpecName]: `import { test, expect } from '@playwright/test';
const control = ['CONTROL', 'SECRET'].join('_');
test('Static assertion', ({}, info) => {
  console.error(control);
  if (info.retry === 0) expect(control).toBe('synthetic expected');
  throw new Error('https://private.invalid/' + control);
});
test(\`Dynamic case \${control}\`, () => { throw control; });
test.describe('setup probe', () => {
  test.beforeEach(() => { throw new Error(control); });
  test('Setup case', () => {});
});
test.describe('teardown probe', () => {
  test.afterEach(() => { throw new Error(control); });
  test('Teardown case', () => {});
});
test('Expected failure', () => { test.fail(); throw new Error(control); });
test('Unexpected pass', () => { test.fail(); });
`,
  }, fixture => {
    const override = runProbe(fixture, ['--reporter=list']);
    assert.equal(override.status, 1);
    assert.doesNotMatch(override.stdout + override.stderr, /CONTROL_SECRET/);
    const report = publicReport(fixture, launchProbe(fixture));
    assert.equal(report.status, 'failed');
    assert.deepEqual(report.run_errors, []);
    assert.deepEqual(report.failures.map(failure => failure.title), [
      'Static assertion', 'Static assertion', 'Dynamic case […]', 'Dynamic case […]',
      'Setup case', 'Setup case', 'Teardown case', 'Teardown case', 'Unexpected pass', 'Unexpected pass',
    ]);
    const first = report.failures[0];
    assert.match(first.id, /^[a-f0-9]{20}-[a-f0-9]{20}$/);
    assert.equal(first.id, report.failures[1].id);
    assert.deepEqual(first.location, { file: probeSpecName, line: 3 });
    assert.equal(first.status, 'failed');
    assert.ok(Number.isInteger(first.duration_ms) && first.duration_ms >= 0);
    assert.equal(first.attempt, 1);
    assert.equal(report.failures[1].attempt, 2);
    assert.deepEqual(first.errors, [{ phase: 'test', category: 'assertion',
      location: { file: probeSpecName, line: 5 }, reason: 'expectation-not-met' }]);
    assert.equal(report.failures[2].errors[0].category, 'thrown-value');
    assert.equal(report.failures[4].errors[0].phase, 'setup');
    assert.equal(report.failures[6].errors[0].phase, 'teardown');
    assert.equal(report.failures[8].errors[0].category, 'unexpected-pass');
  });
});

for (const stage of ['setup', 'teardown', 'setup-cleanup']) {
  test(`CI diagnostics classify global ${stage} without copying errors`, () => {
    const hookFile = 'tests/browser/global-hook.mjs';
    const hook = stage === 'setup-cleanup'
      ? "export default function () { return () => { throw new Error('CONTROL_SECRET'); }; }"
      : "export default function () { console.error('CONTROL_SECRET'); throw new Error('CONTROL_SECRET'); }";
    const option = stage === 'teardown' ? 'globalTeardown' : 'globalSetup';
    receiptProbe({
      [probeConfigName]: probeConfig(`${option}: './global-hook.mjs'`),
      [probeSpecName]: "import { test } from '@playwright/test'; test('Smoke', () => {});",
      [hookFile]: hook,
    }, fixture => {
      const report = publicReport(fixture, launchProbe(fixture));
      assert.deepEqual(report.failures, []);
      assert.equal(report.run_errors.length, 1);
      const error = report.run_errors[0];
      assert.deepEqual(error.location, { file: hookFile, line: 1 });
      assert.equal(error.phase, stage === 'setup' ? 'setup' : 'teardown');
      assert.equal(error.category, 'exception');
      assert.equal(error.attempt, 3);
    });
  });
}

test('CI launcher publishes FAIL for config errors before the reporter starts', () => {
  receiptProbe({
    [probeConfigName]: "throw new Error('CONTROL_SECRET in config');",
    [probeSpecName]: "import { test } from '@playwright/test'; test('Smoke', () => {});",
  }, fixture => {
    const report = publicReport(fixture, launchProbe(fixture));
    assert.equal(report.tests, 0);
    assert.deepEqual(report.failures, []);
    assert.deepEqual(report.run_errors.map(({ phase, category, reason }) => [phase, category, reason]),
      [['startup', 'launcher', 'report-unavailable']]);
  });
});

test('ADM-VIS-03 receipt records only allowlisted timings and completed waits', () => {
  receiptProbe({
    [probeConfigName]: probeConfig("testMatch: 'adm-vis-03.spec.mjs'"),
    'tests/browser/adm-vis-03.spec.mjs': `import { test } from '@playwright/test';
test('Measured ADM scenario', ({}, info) => {
  info.annotations.push(
    { type: 'adm-vis-03-phase', description: 'scenario-started:100' },
    { type: 'adm-vis-03-await', description: 'batch-assignment-response:end' },
    { type: 'adm-vis-03-phase', description: 'scenario-threw:210' },
    { type: 'adm-vis-03-phase', description: 'server-stop-started:212' },
    { type: 'adm-vis-03-await', description: 'stand-shutdown:end' },
    { type: 'adm-vis-03-phase', description: 'server-stop-finished:240' },
    { type: 'adm-vis-03-phase', description: 'database-cleanup-started:241' },
    { type: 'adm-vis-03-phase', description: 'database-cleanup-finished:280' },
    { type: 'adm-vis-03-phase', description: 'database-cleanup-finished:CONTROL_SECRET' },
    { type: 'adm-vis-03-phase', description: 'unknown:42' },
  );
  throw new Error('CONTROL_SECRET');
});`,
  }, fixture => {
    const report = publicReport(fixture, launchProbe(fixture));
    assert.deepEqual(report.adm_vis_03_timing, [{
      status: 'failed',
      last_completed_wait: 'batch-assignment-response',
      phases_ms: { 'scenario-started': 100, 'scenario-threw': 210, 'server-stop-started': 212,
        'server-stop-finished': 240, 'database-cleanup-started': 241, 'database-cleanup-finished': 280 },
    }]);
  });
});

test('ADM-VIS-03 keeps its scenario deadline and runs stand cleanup separately', () => {
  const cleanupModule = 'tests/browser/fixtures/adm-vis-stand-cleanup.mjs';
  const proof = '.test-stand/adm-cleanup-proof';
  receiptProbe({
    [probeConfigName]: probeConfig('timeout: 1000'),
    [cleanupModule]: fs.readFileSync(path.join(root, cleanupModule)),
    [probeSpecName]: `import { test } from './fixtures/adm-vis-stand-cleanup.mjs';
import { mkdirSync, writeFileSync } from 'node:fs';
import { setTimeout as delay } from 'node:timers/promises';

test('Inline cleanup reaches the scenario deadline', async () => {
  try {
    await delay(650);
  } finally {
    await delay(650);
  }
});

test('Deferred cleanup has its own lifecycle', async ({ deferStandCleanup }) => {
  deferStandCleanup(() => delay(650));
  await delay(650);
});

test('Scenario timeout still triggers deferred cleanup', async ({ deferStandCleanup }) => {
  deferStandCleanup(async () => {
    await delay(50);
    mkdirSync('.test-stand', { recursive: true });
    writeFileSync('${proof}', 'done');
  });
  await new Promise(() => {});
});`,
  }, fixture => {
    const report = publicReport(fixture, launchProbe(fixture));
    assert.deepEqual(report.attempts, { passed: 1, failed: 0, timedOut: 2, skipped: 0, interrupted: 0 });
    assert.deepEqual(report.failures.map(failure => failure.title), [
      'Inline cleanup reaches the scenario deadline',
      'Scenario timeout still triggers deferred cleanup',
    ]);
    assert.ok(report.failures.every(failure => failure.errors[0].reason === 'deadline-exceeded'));
    assert.equal(fs.readFileSync(path.join(fixture.dir, proof), 'utf8'), 'done');
  });
});
