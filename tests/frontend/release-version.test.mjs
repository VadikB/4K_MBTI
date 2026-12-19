import assert from 'node:assert/strict';
import test from 'node:test';

import { isReleaseVersion, resolveReleaseVersion } from '../../web/js/release-version.js';

test('release format accepts three numeric parts only', () => {
  assert.equal(isReleaseVersion('2.0.10'), true);
  for (const value of ['', '2.0', '2.0.1.0', '02.0.1', '2.0.1\n', null, undefined]) {
    assert.equal(isReleaseVersion(value), false);
  }
});

test('only an available runtime release is displayed', () => {
  for (const value of [undefined, null, '', '0.0.0', 'invalid']) {
    assert.equal(resolveReleaseVersion(value, '2.0.1'), null);
  }
  assert.equal(resolveReleaseVersion('2.0.1', null), '2.0.1');
  assert.equal(resolveReleaseVersion('2.0.1', '2.0.1'), '2.0.1');
});

test('runtime release takes precedence and reports a mismatch with the bundle', () => {
  const oldError = console.error;
  const errors = [];
  console.error = (message) => errors.push(message);
  try {
    assert.equal(resolveReleaseVersion('2.0.2', '2.0.1'), '2.0.2');
  } finally {
    console.error = oldError;
  }
  assert.deepEqual(errors, ['Release mismatch: frontend 2.0.1, backend 2.0.2']);
});
