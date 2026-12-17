import assert from 'node:assert/strict';
import test from 'node:test';
import { clearOwnerDrafts, hasUnconfirmedDrafts } from '../../web/js/answer-drafts.js';

const draft = (owner) => `agent4k.answerDraft:v1:${owner}:cycle:situation:dialogue:start`;
const pending = (owner) => `agent4k.assessmentPending:cycle:situation:${owner}`;
const resolved = (owner) => `${pending(owner)}:resolved:request`;
const current = 'agent4k.assessmentDraft:scope';
const storageFixture = (records) => Object.defineProperties(records, {
  getItem: { value: (key) => records[key] ?? null },
  removeItem: { value: (key) => { delete records[key]; } },
});

test('logout removes historical browser copies for exactly the signed-out owner', () => {
  const storage = storageFixture({
    [draft('8')]: JSON.stringify({ confirmed: false }),
    [draft('80')]: JSON.stringify({ confirmed: false }),
    [pending('8')]: '{}', [pending('80')]: '{}',
    [resolved('8')]: '{}', [resolved('80')]: '{}',
    [current]: '{}',
  });
  assert.equal(hasUnconfirmedDrafts('8', storage), true);
  clearOwnerDrafts('8', storage);
  assert.deepEqual(Object.keys(storage), [draft('80'), pending('80'), resolved('80'), current]);
  assert.equal(hasUnconfirmedDrafts('8', storage), false);
  assert.equal(hasUnconfirmedDrafts('80', storage), true);
});

test('logout still warns about alternative edits or unreadable local copies', () => {
  const storage = storageFixture({ [draft('8')]: '{"confirmed":true}', [draft('9')]: 'invalid' });
  assert.equal(hasUnconfirmedDrafts('8', storage), false);
  assert.equal(hasUnconfirmedDrafts('9', storage), true);
  storage[draft('8')] = JSON.stringify({ confirmed: true, alternatives: [{ text: 'another edit' }] });
  assert.equal(hasUnconfirmedDrafts('8', storage), true);
});
