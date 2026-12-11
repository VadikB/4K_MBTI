import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

const onboarding = fs.readFileSync('web/js/screens/onboarding.js', 'utf8');

const router = fs.readFileSync('web/js/router.js', 'utf8');







test('W02 displays server-resolved assignment timing and restores the prepared snapshot', () => {
  assert.match(onboarding, /assigned_timing\?\.status === 'resolved'/);
  assert.match(onboarding, /на ответы/);
  assert.match(onboarding, /Ситуаций в плане/);
  assert.match(onboarding, /Завершить оценку нужно в течение/);
  assert.match(onboarding, /Перейти к оценке/);
  assert.match(onboarding, /preparedPlanSnapshot\?\.plan/);
  assert.doesNotMatch(onboarding, /Назначенный общий бюджет/);
  assert.doesNotMatch(onboarding, /Ориентировочная общая длительность/);
  assert.doesNotMatch(onboarding, /(?:default|fallback).*60/i);
});
