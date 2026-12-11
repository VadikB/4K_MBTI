import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

const interview = fs.readFileSync('web/js/screens/interview.js', 'utf8');

test('P03 keeps historical return explicit and uses ordinary runtime polling', () => {
  assert.doesNotMatch(interview, /\/presence/);
  assert.match(interview, /return-state/);
  assert.match(interview, /const snapshot = renderProductRuntime\(saved\)/);
  assert.match(interview, /return-continue/);
  assert.match(interview, /if \(await loadReturnState\(\{ generation, isCurrent: current \}\)\) return null/);
  assert.match(interview, /M7_RETURN_CURRENT_POSITION_NOT_FOUND/);
  assert.match(interview, /const pending = pendingReturnContinue\(value\)/);
  assert.match(interview, /idempotency_key: pending\.key/);
  assert.match(interview, /clearConfirmedReturnContinue\(saved\)/);
  assert.match(interview, /state\.assessmentTotalCases = totalPositions/);
  assert.match(interview, /if \(!\(await loadReturnState\(\)\)\)/);
  assert.match(interview, /Продолжить/);
});

test('P3-B keeps unknown timing distinct from zero or unlimited time', () => {
  assert.match(interview, /serverRemainingSeconds/);
  assert.match(interview, /Остаток времени выполнения уточняется/);
  assert.doesNotMatch(interview, /value\.remaining_seconds \|\| 0/);
  assert.doesNotMatch(interview, /prefix \+ 'Без лимита'/);
});
