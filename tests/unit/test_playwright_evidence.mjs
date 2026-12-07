import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { test } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { browserEvidence } from '../browser/fixtures/run-evidence.mjs';

const root = fileURLToPath(new URL('../..', import.meta.url));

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
