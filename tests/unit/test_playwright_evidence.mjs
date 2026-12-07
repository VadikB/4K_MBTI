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
